"""`nap trim-idle`, with real git worktrees and APFS files. No cargo is needed."""
import collections
import errno
import fcntl
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

from nap import worktree
from nap.cargo import apfs, idle, project, restore, trim

from . import cargo_fake as fake
from .util import git, hide_cargo_settings, put

TEXT = "a compiler writes the same words many times. " * 5000  # 220 KB, and small when compressed
MINUTE, HOUR = 60, 3600
LIBRARY = "build/app/%s/out/libapp.rlib" % fake.HASH
DATA = "incremental/app-1/s-1/dep-graph.bin"


class TrimIdle(unittest.TestCase):
    """A donor and the worktree `one`. cargo has built in both of them."""

    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, True)
        hide_cargo_settings(self, os.path.join(self.base, "home"))
        self.donor = os.path.join(self.base, "donor")
        git(self.base, "init", "-q", "-b", "main", self.donor)
        fake.make_project(self.donor)
        put(os.path.join(self.donor, ".gitignore"), "/target\n")
        git(self.donor, "add", "-A")
        git(self.donor, "commit", "-q", "-m", "first")
        self.one = self.add_worktree("one")
        for root in (self.donor, self.one):
            self.build(root)

    def add_worktree(self, name):
        path = os.path.join(self.base, name)
        git(self.donor, "worktree", "add", "-q", "-b", name, path)
        return path

    def build(self, root):
        """Do what a build does. The incremental data is the newest file, as in a real build."""
        fake.make_build(root)
        for name in (LIBRARY, DATA):
            put(self.file(name, root), TEXT)

    def file(self, name, root=None):
        return os.path.join(root or self.one, "target", "debug", name)

    def run_it(self, after, free=2 * idle.MIN_FREE, **kwargs):
        """Run `trim_idle` AFTER this many seconds, with FREE bytes on the disk. Return each Result by the folder name."""
        usage = collections.namedtuple("usage", "free")(free)
        with mock.patch.object(time, "time", return_value=time.time() + after), \
                mock.patch.object(shutil, "disk_usage", return_value=usage):
            # A log line would be a wait or a warning.
            results = idle.trim_idle(self.donor, 30 * MINUTE, 24 * HOUR, log=self.fail, **kwargs)
            return {os.path.basename(result.root): result for result in results}

    def text(self, after, name="one", **kwargs):
        return self.run_it(after, **kwargs)[name].text

    def assertUntouched(self, root=None):
        for name in (LIBRARY, DATA):
            self.assertFalse(apfs.is_compressed(os.stat(self.file(name, root))), name)
        self.assertFalse(os.path.exists(os.path.join(root or self.one, "target", idle.FILE)))

    # What happens to an idle worktree.

    def test_after_a_short_time_the_incremental_data_stays(self):
        result = self.run_it(31 * MINUTE)["one"]
        for name in (LIBRARY, DATA):
            self.assertTrue(apfs.is_compressed(os.stat(self.file(name))), name)
        self.assertGreater(result.freed, len(TEXT))
        self.assertEqual(result.text, "%.1f MiB freed, the incremental data stays" % (result.freed / 2**20))

    def test_after_a_long_time_the_incremental_data_goes(self):
        result = self.run_it(25 * HOUR)["one"]
        self.assertTrue(apfs.is_compressed(os.stat(self.file(LIBRARY))))
        self.assertFalse(os.path.exists(self.file("incremental")))
        self.assertEqual(result.text, "%.1f MiB freed" % (result.freed / 2**20))

    def test_on_a_full_disk_the_incremental_data_goes_at_once(self):
        # The compressed copies need free space, so something must go first.
        self.assertNotIn("stays", self.text(31 * MINUTE, free=idle.MIN_FREE - 1))
        self.assertFalse(os.path.exists(self.file("incremental")))

    def test_a_dry_run_changes_nothing(self):
        for after, text in ((31 * MINUTE, "at least 0.0 MiB would be freed, the incremental data stays"),
                            (25 * HOUR, "at least 0.2 MiB would be freed")):
            with self.subTest(after=after):
                self.assertEqual(self.text(after, dry_run=True), text)
                self.assertUntouched()

    # The next runs.

    def test_the_same_trim_does_not_run_again(self):
        # The full trim deletes the newest file. This must not look like another build.
        for after in (31 * MINUTE, 25 * HOUR):
            with self.subTest(after=after):
                self.assertIn("freed", self.text(after))
                with mock.patch.object(trim, "trim_locked", side_effect=AssertionError("it runs again")):
                    self.assertEqual(self.text(after), "skipped, it is trimmed already")

    def test_after_a_full_trim_the_smaller_one_does_not_run(self):
        self.text(31 * MINUTE, free=0)
        self.assertEqual(self.text(31 * MINUTE), "skipped, it is trimmed already")

    def test_a_new_build_is_trimmed_again(self):
        self.text(31 * MINUTE)
        put(self.file(LIBRARY), TEXT + "two")
        self.assertEqual(self.text(0), "skipped, the last build was 0 minutes ago")
        self.assertIn("freed", self.text(31 * MINUTE))
        self.assertTrue(apfs.is_compressed(os.stat(self.file(LIBRARY))))

    # The worktrees that stay as they are.

    def test_a_worktree_in_use_stays(self):
        self.assertEqual(self.text(29 * MINUTE), "skipped, the last build was 29 minutes ago")
        self.assertUntouched()

    def test_the_donor_stays_also_with_another_path_to_it(self):
        link = os.path.join(self.base, "link")
        os.symlink(self.donor, link)
        # macOS finds the folder with this name too.
        for path in (link, os.path.join(self.base, "DONOR")):
            with self.subTest(path):
                self.donor = path
                self.assertEqual(self.text(25 * HOUR, "donor"), "skipped, it is the donor")
                self.assertUntouched(self.donor)

    def test_a_folder_that_is_no_worktree_is_refused(self):
        # nap could not see which worktree is the donor, and would trim it.
        self.donor = os.path.dirname(put(os.path.join(self.donor, "part", "Cargo.toml")))
        with self.assertRaisesRegex(project.CargoError, "part is not the root folder of a git worktree"):
            self.run_it(25 * HOUR)
        self.assertUntouched()

    def test_a_worktree_with_a_running_build_stays_and_nobody_waits(self):
        for name in (".cargo-build-lock", ".cargo-lock"):
            with self.subTest(name), open(self.file(name)) as f:
                fcntl.flock(f, fcntl.LOCK_EX)
                self.assertEqual(self.text(25 * HOUR), "skipped, cargo or nap runs there")
                self.assertUntouched()

    def test_a_worktree_without_a_build_of_its_own_stays(self):
        # It has the files of the donor. Their times are older than the worktree.
        new = self.add_worktree("new")
        os.symlink("libapp.rlib", self.file("build/dep/%s/out/link" % fake.HASH, self.donor))
        restore.restore(self.donor, new, log=lambda _: None)
        os.utime(self.file(".cargo-lock", new))  # cargo can open the lock and then build nothing
        self.assertEqual(self.text(25 * HOUR, "new"), "skipped, it has no build of its own yet")
        self.assertTrue(os.path.exists(self.file(DATA, new)))
        put(self.file(LIBRARY, new), TEXT)
        self.assertIn("freed", self.text(25 * HOUR, "new"))

    def test_worktrees_without_a_cargo_build(self):
        self.add_worktree("no-build")
        put(os.path.join(self.add_worktree("swift"), "Package.swift"))
        self.build(os.path.join(self.base, "swift"))
        shutil.rmtree(self.add_worktree("gone"))
        results = self.run_it(25 * HOUR)
        self.assertEqual(set(results), {"donor", "one", "no-build", "swift"})
        for name in ("no-build", "swift"):
            self.assertEqual(results[name].text, "skipped, it has no cargo build")

    def test_after_an_error_the_other_worktrees_go_on(self):
        two = self.add_worktree("two")
        self.build(two)
        real = trim.trim_locked

        def trim_locked(target, *args):
            if target.startswith(self.one):
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(target, *args)

        with mock.patch.object(trim, "trim_locked", side_effect=trim_locked):
            results = self.run_it(31 * MINUTE)
        self.assertEqual((results["one"].failed, results["two"].failed), (True, False))
        self.assertIn("No space left on device", results["one"].text)
        self.assertTrue(apfs.is_compressed(os.stat(self.file(LIBRARY, two))))
        self.assertIn("freed", self.text(31 * MINUTE))  # the next run tries it again


class Folders(unittest.TestCase):
    def test_a_folder_name_with_odd_characters(self):
        base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        main, odd = os.path.join(base, "main"), os.path.join(base, "wörk tree")
        git(base, "init", "-q", main)
        git(main, "commit", "-q", "--allow-empty", "-m", "first")
        git(main, "worktree", "add", "-q", "--detach", odd)
        for folder in (main, odd):
            self.assertEqual(worktree.folders(folder), [main, odd])


if __name__ == "__main__":
    unittest.main()
