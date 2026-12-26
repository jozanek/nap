"""`restore` for a cargo project: the checks, and the files that NEW gets. No cargo is needed."""
import fcntl
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from nap import donor, status
from nap.cargo import build, idle, project, restore
from nap.restore import RestoreError
from nap.swift.toolchain import Toolchain

from . import cargo_fake as fake
from .test_donor import other_volume
from .util import files, git, hide_cargo_settings, put, read, warnings_in

# The real one: if nap asks it about a cargo project, it starts `swiftc`, and the check in `__init__.py` fails.
TOOLCHAIN = Toolchain()


class WithFolders(unittest.TestCase):
    """OLD is a good donor for NEW. Each test breaks something."""

    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, True)
        hide_cargo_settings(self, os.path.join(self.base, "home"))
        self.config = os.path.join(self.base, ".cargo", "config.toml")
        put(self.config, '[build]\nrustc-wrapper = "%s"\n' % project.WRAPPER)
        self.old, self.new = os.path.join(self.base, "donor"), os.path.join(self.base, "new")
        for root in (self.old, self.new):
            fake.make_project(root)
        self.make_old_build()
        self.lines = []

    def make_old_build(self, **kwargs):
        shutil.rmtree(os.path.join(self.old, "target"), ignore_errors=True)
        fake.make_build(self.old, **kwargs)
        build._save(self.old, build.Saved([["test", "--no-run"]], True))

    def restore(self, **kwargs):
        restore.restore(self.old, self.new, log=self.lines.append, **kwargs)

    # Ways to break the folders.

    def link_old_target(self):
        os.rename(os.path.join(self.old, "target"), os.path.join(self.base, "elsewhere"))
        os.symlink(os.path.join(self.base, "elsewhere"), os.path.join(self.old, "target"))

    def use_a_vendor_folder(self):
        put(os.path.join(self.old, ".cargo", "config.toml"), '[source.v]\ndirectory = "vendor"\n')

    def remove_old_build(self):
        shutil.rmtree(os.path.join(self.old, "target"))

    def remove_old_lock_file(self):
        os.remove(os.path.join(self.old, "Cargo.lock"))

    def link_new_target(self):
        os.symlink(os.path.join(self.base, "nowhere"), os.path.join(self.new, "target"))  # a link to nothing

    def remove_new(self):
        shutil.rmtree(self.new)

    def make_new_target(self):
        os.mkdir(os.path.join(self.new, "target"))

    def use_the_same_folder(self):
        self.new = self.old

    # Ways to make the first build in NEW slower.

    def remove_the_wrapper(self):
        os.remove(self.config)

    def build_without_the_wrapper(self):
        build._save(self.old, build.Saved([["test"]], False))

    PROBLEMS = (
        (use_the_same_folder, "OLD and NEW are the same folder", "Give another folder as NEW."),
        (link_old_target, "{old}/target is a symlink.", "Use a real folder."),
        (use_a_vendor_folder, "OLD has its dependencies in {old}/vendor.", "Build NEW with cargo."),
        (remove_old_build, "There is no cargo build in {old}/target.", "`nap build {old} -- test --no-run`."),
        (remove_old_lock_file, "{old} has no Cargo.lock", "Build OLD again with `nap build {old}`."),
        (link_new_target, "{new}/target is a symlink.", "If a branch tracks the link, remove it from the branch."),
        (remove_new, "{new} is not a folder.", "Make the worktree first."),
        (make_new_target, "{new}/target exists already.", "or remove the folder and restore again."),
    )
    NOTES = (
        (remove_the_wrapper, "compiles your own packages in full. It would be faster with nap's rustc wrapper. "
                             "Put these lines in {base}/.cargo/config.toml and run `nap build {old}`:\n[build]\n",
         'rustc-wrapper = "%s"' % project.WRAPPER),
        (build_without_the_wrapper, "compiles your own packages in full.",
         "`nap build {old}` prevents this for the next worktree."),
    )

    def broken(self, cases):
        """Break the folders in the way of each of CASES. Yield the start and the end of the expected text."""
        for break_it, start, end in cases:
            with self.subTest(break_it.__name__):
                self.setUp()
                break_it(self)
                yield tuple(text.format(base=self.base, old=self.old, new=self.new) for text in (start, end))


class Checks(WithFolders):
    def test_a_good_donor_has_no_findings(self):
        self.assertEqual(restore.check(self.old, self.new).findings, [])

    def test_a_problem_stops_the_restore_also_with_force(self):
        for start, end in self.broken(self.PROBLEMS):
            verdict = restore.check(self.old, self.new)
            self.assertEqual([f.effect for f in verdict.findings], [donor.WRONG])
            text = verdict.error()
            self.assertIn(start, text)
            self.assertTrue(text.endswith(end), text)  # the last sentence is the next step
            self.assertEqual(status.status(TOOLCHAIN, self.old, self.new)[0], "PROBLEM: " + text)
            with self.assertRaises(RestoreError) as cm:
                self.restore(force=True)
            self.assertEqual(str(cm.exception), text)

    def test_a_slow_first_build_is_a_warning(self):
        for start, end in self.broken(self.NOTES):
            text, = restore.check(self.old, self.new).warnings()
            self.assertIn(start, text)
            self.assertTrue(text.endswith(end), text)
            self.assertEqual(status.status(TOOLCHAIN, self.old, self.new)[:2],
                             ["warning: " + text, "ok: `nap restore` can use this donor"])
            self.restore()
            self.assertEqual(warnings_in(self.lines), ["warning: " + text])

    def test_the_problems_of_both_folders_come_together(self):
        self.remove_old_build()
        self.make_new_target()
        self.assertEqual(len(restore.check(self.old, self.new).findings), 2)

    def test_nap_new_asks_before_the_folder_exists(self):
        self.remove_new()
        self.assertEqual(restore.check(self.old, self.new, new_exists=False).findings, [])

    def test_another_volume_is_a_warning(self):
        with other_volume(self.new):
            verdict = restore.check(self.old, self.new)
        self.assertIsNone(verdict.error())
        self.assertIn("different volumes", verdict.warnings()[0])


class Files(WithFolders):
    def target(self, root):
        return files(os.path.join(root, "target"))

    def test_the_new_worktree_gets_the_dependencies_and_the_incremental_data(self):
        for profile in ("debug", "aarch64-apple-darwin/release"):
            with self.subTest(profile):
                self.setUp()
                self.make_old_build(profile=profile)
                before = self.target(self.old)
                self.restore()
                self.assertEqual(self.target(self.new), {"CACHEDIR.TAG", ".rustc_info.json", "nap.json"} | {
                    os.path.join(profile, name) for name in (
                        ".cargo-lock", "incremental/app-1/s-1/dep-graph.bin",
                        "build/dep/%s/fingerprint/state" % fake.HASH, "build/dep/%s/out/libdep.rlib" % fake.HASH)})
                self.assertEqual(self.target(self.old), before)
                self.assertEqual(warnings_in(self.lines), [])

    def test_the_folders_of_an_older_cargo(self):
        self.make_old_build(old_layout=True)
        self.restore()
        self.assertEqual({name for name in self.target(self.new) if name.startswith(("debug/build", "debug/.finger"))}, {
            "debug/.fingerprint/dep-%s/state" % fake.HASH, "debug/build/dep-%s/output" % fake.HASH})
        self.assertIn("debug/deps/libdep-%s.rlib" % fake.HASH, self.target(self.new))

    def test_a_dependency_that_is_an_own_package_in_new_compiles_again(self):
        put(os.path.join(self.new, "Cargo.lock"), '[[package]]\nname = "dep"\nversion = "1.0.0"\n')
        self.restore()
        self.assertFalse([name for name in self.target(self.new) if "/build/" in name])

    def test_file_times_and_the_marks_of_cargo_stay(self):
        # cargo compares the times. The marks keep the folder out of a backup and out of the cloud.
        name = os.path.join("target", "debug", "build", "dep", fake.HASH, "out", "libdep.rlib")
        os.utime(os.path.join(self.old, name), ns=(1_000_000_001, 2_000_000_002))
        subprocess.run(["xattr", "-w", "a.mark", "of cargo", os.path.join(self.old, "target")], check=True)
        self.restore()
        self.assertEqual(os.stat(os.path.join(self.new, name)).st_mtime_ns, 2_000_000_002)
        mark = subprocess.run(["xattr", "-p", "a.mark", os.path.join(self.new, "target")], capture_output=True, text=True)
        self.assertEqual(mark.stdout, "of cargo\n")

    def test_restore_waits_for_a_build_in_the_donor(self):
        with open(os.path.join(self.old, "target", "debug", ".cargo-build-lock")) as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            waiting = threading.Event()

            def log(line):
                self.lines.append(line)
                if line.startswith("waiting for"):
                    waiting.set()

            thread = threading.Thread(target=restore.restore, args=(self.old, self.new), kwargs={"log": log})
            thread.start()
            self.assertTrue(waiting.wait(10))
            self.assertFalse(os.path.exists(os.path.join(self.new, "target")))
            # That build ends with these files. They are newer than the restore, but they are no build in NEW.
            put(os.path.join(self.old, "target", "debug", "incremental", "app-1", "s-1", "dep-graph.bin"), "new")
            build._save(self.old, build.Saved([["test", "--no-run"]], True))
        thread.join(10)
        target = os.path.join(self.new, "target")
        self.assertTrue(os.path.exists(os.path.join(target, build.FILE)))
        self.assertEqual((idle.last_build(target), build.ran_in(target)), (None, False))
        self.assertTrue(build.ran_in(os.path.join(self.old, "target")))


class Failure(WithFolders):
    """Until `target` is ready, it does not appear. A build in a half finished clone could use files of the donor."""

    def assertOnlySources(self):
        self.assertEqual(sorted(os.listdir(self.new)), ["Cargo.lock", "Cargo.toml"])

    def test_a_failed_copy_leaves_nothing(self):
        with mock.patch.object(subprocess, "run", return_value=mock.Mock(returncode=1)):
            with self.assertRaisesRegex(RestoreError, "copying .* failed"):
                self.restore()
        self.assertOnlySources()

    def test_a_stop_with_ctrl_c_leaves_nothing(self):
        with mock.patch.object(project, "delete_units", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.restore()
        self.assertOnlySources()

    def test_a_target_folder_that_another_program_makes_meanwhile_stays(self):
        theirs = os.path.join(self.new, "target", "debug", "theirs")
        with mock.patch.object(project, "delete_units", side_effect=lambda *_: put(theirs, "keep")):
            with self.assertRaisesRegex(RestoreError, "another program made"):
                self.restore()
        self.assertEqual(read(theirs, "r"), "keep")
        self.assertEqual(sorted(os.listdir(self.new)), ["Cargo.lock", "Cargo.toml", "target"])

    def test_git_does_not_show_the_private_folder(self):
        git(self.new, "init", "-q")
        git(self.new, "add", "-A")
        git(self.new, "commit", "-q", "-m", "one")
        seen = []

        def look(*_):
            seen.append((sorted(os.listdir(self.new)), git(self.new, "status", "--porcelain")))

        with mock.patch.object(project, "delete_units", side_effect=look):
            self.restore()
        (names, shown), = seen
        self.assertTrue([name for name in names if name.startswith(".target-nap-")])
        self.assertEqual(shown, "")


del WithFolders  # else unittest runs it too

if __name__ == "__main__":
    unittest.main()
