"""The cargo part with a real cargo and a small workspace (see cargo_sample.py)."""
import glob
import os
import shutil
import tempfile
import time
import unittest

from nap import cli, worktree
from nap.cargo import build, idle, project, restore, trim
from nap.swift.toolchain import Toolchain

from . import cargo_sample as sample
from .util import git, hide_cargo_settings, read, warnings_in, write

TEST = ("test", "--no-run")


@unittest.skipUnless(os.environ.get("NAP_SLOW") == "1", "slow: needs macOS and Rust")
class CargoCase(unittest.TestCase):
    wrapper = True
    environment = {}

    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="nap-"))
        self.addCleanup(shutil.rmtree, self.base)
        # With another CARGO_HOME, the tests do not write in ~/.cargo.
        hide_cargo_settings(self, os.path.join(self.base, "home"), **self.environment)
        self.donor = sample.make(self.base)
        if self.wrapper:
            sample.use_wrapper(self.base)
        self.lines = []

    def new_worktree(self, name):
        path = os.path.join(self.base, "worktrees", name)
        git(self.donor, "worktree", "add", "-q", "-b", name, path)
        return path

    def edit(self, root, text="text two"):
        path = os.path.join(root, "src", "lib.rs")
        write(path, read(path, "r").replace("text one", text), "w")

    def reused_objects(self, root, since):
        """The object files that rustc took from older incremental data, after a build that started at SINCE."""
        objects = glob.glob(os.path.join(root, "target", "debug", "incremental", "*", "s-*", "*.o"))
        self.assertTrue(objects)
        return [path for path in objects if os.stat(path).st_mtime < since]


class RestoreTest(CargoCase):
    def test_new_worktree(self):
        self.assertEqual(build.build(self.donor, list(TEST), log=self.lines.append), 0)
        # The folder name has another length. Swift does not allow this, but cargo does.
        new = worktree.new_worktree(Toolchain(), self.donor, "topic/a-longer-name", log=self.lines.append)
        self.assertEqual(os.path.basename(new), "topic-a-longer-name")
        self.assertEqual(warnings_in(self.lines), [])
        self.assertEqual(git(new, "status", "--porcelain"), "")
        self.edit(new)
        start = time.time()
        self.assertEqual(sample.compiled(new, *TEST), {"app", "helper"})
        self.assertTrue(self.reused_objects(new, start))
        self.assertEqual(sample.run(new), {
            "text": "text two, made", "manifest": new, "build script": new, "helper": new + "/helper"})
        sample.cargo(new, "test")
        self.assertEqual(sample.compiled(new, *TEST), set())
        # The donor did not change.
        self.assertEqual(sample.compiled(self.donor, *TEST), set())
        self.assertEqual(sample.run(self.donor)["text"], "text one, made")

    def test_worktree_that_is_older_than_the_build(self):
        # cargo compares file times. The change in NEW is older than the build of OLD.
        new = self.new_worktree("new")
        self.edit(new)
        time.sleep(0.1)
        build.build(self.donor, list(TEST), log=self.lines.append)
        restore.restore(self.donor, new, log=self.lines.append)
        sample.cargo(new, *TEST)
        self.assertEqual(sample.run(new)["text"], "text two, made")

    def test_donor_is_deleted(self):
        build.build(self.donor, list(TEST), log=self.lines.append)
        new = self.new_worktree("new")
        restore.restore(self.donor, new, log=self.lines.append)
        os.rename(os.path.join(self.donor, "target"), os.path.join(self.base, "gone"))
        self.assertEqual(sample.compiled(new, *TEST), {"app", "helper"})
        sample.cargo(new, "test")

    def test_clippy(self):
        if not shutil.which("cargo-clippy"):
            self.skipTest("clippy is not installed")
        command = ["clippy", "--all-targets"]
        build.build(self.donor, command, log=self.lines.append)
        new = self.new_worktree("new")
        restore.restore(self.donor, new, log=self.lines.append)
        self.assertEqual(sample.compiled(new, *command), {"app", "helper"})


class OldLayoutTest(RestoreTest):
    """The same with the folder layout of cargo before 1.100."""

    environment = {"__CARGO_TEMPORARY_BUILD_DIR_NEW_LAYOUT_OPT_OUT": "1"}

    def test_new_worktree(self):
        super().test_new_worktree()
        self.assertTrue(os.path.isdir(os.path.join(self.donor, "target", "debug", ".fingerprint")))


class WithoutWrapperTest(CargoCase):
    wrapper = False

    def test_restore_warns_and_works(self):
        build.build(self.donor, list(TEST), log=self.lines.append)
        new = self.new_worktree("new")
        restore.restore(self.donor, new, log=self.lines.append)
        self.assertEqual(len(warnings_in(self.lines)), 1)
        self.assertIn(project.WRAPPER, warnings_in(self.lines)[0])
        self.assertEqual(sample.compiled(new, *TEST), {"app", "helper"})
        sample.cargo(new, "test")

    def test_the_wrapper_comes_later(self):
        build.build(self.donor, list(TEST), log=self.lines.append)
        sample.use_wrapper(self.base)
        self.assertIn("nap build", restore.check(self.donor, self.new_worktree("one")).warnings()[0])
        # cargo sees no change, but the incremental data must be made again.
        build.build(self.donor, log=self.lines.append)
        new = self.new_worktree("two")
        self.assertEqual(restore.check(self.donor, new).findings, [])
        restore.restore(self.donor, new, log=self.lines.append)
        self.edit(new)
        start = time.time()
        sample.cargo(new, *TEST)
        self.assertTrue(self.reused_objects(new, start))


class WrapperTest(CargoCase):
    def test_an_integration_test_has_incremental_data_only_for_cargo_check(self):
        folders = os.path.join(self.donor, "target", "debug", "incremental", "run-*")
        sample.cargo(self.donor, *TEST)
        self.assertEqual(glob.glob(folders), [])
        sample.cargo(self.donor, "check", "--all-targets")
        self.assertEqual(len(glob.glob(folders)), 1)


class TrimTest(CargoCase):
    def setUp(self):
        super().setUp()
        self.new = self.new_worktree("new")
        for text in ("text two", "text three"):  # the second build leaves unused object files (cargo 1.100 and older)
            self.edit(self.new, text)
            sample.cargo(self.new, *TEST)

    def test_cargo_compiles_nothing_after_a_trim(self):
        self.assertEqual(sample.compiled(self.new, *TEST), set())
        before = sample.run(self.new)
        trim.trim(self.new, log=self.lines.append)
        self.assertEqual(warnings_in(self.lines), [])
        self.assertFalse(os.path.exists(os.path.join(self.new, "target", "debug", "incremental")))
        self.assertEqual(sample.run(self.new), before)
        self.assertEqual(sample.compiled(self.new, *TEST), set())
        sample.cargo(self.new, "test")

    def test_keep_incremental(self):
        trim.trim(self.new, keep_incremental=True, log=self.lines.append)
        self.assertEqual(sample.compiled(self.new, *TEST), set())
        self.edit(self.new, "text four")
        start = time.time()
        sample.cargo(self.new, *TEST)
        self.assertTrue(self.reused_objects(self.new, start))


class TrimIdleTest(CargoCase):
    def trim_idle(self, full_after):
        """Trim each worktree that no build uses at this moment. Return the texts by the folder name."""
        results = idle.trim_idle(self.donor, 0, full_after, log=self.lines.append)
        return {os.path.basename(result.root): result.text for result in results}

    def test_after_both_trims_cargo_compiles_nothing(self):
        build.build(self.donor, list(TEST), log=self.lines.append)
        used, new = (worktree.new_worktree(Toolchain(), self.donor, name, log=self.lines.append)
                     for name in ("used", "new"))
        self.edit(used)
        sample.cargo(used, *TEST)
        for full_after, end in ((3600, "MiB freed, the incremental data stays"),
                                (0, "MiB freed, the incremental data is deleted")):
            with self.subTest(end):
                texts = self.trim_idle(full_after)
                self.assertTrue(texts["used"].endswith(end), texts)
                self.assertEqual(texts["new"], "skipped, it has no build of its own yet")
                self.assertEqual(texts[os.path.basename(self.donor)], "skipped, it is the donor")
                self.assertEqual(sample.compiled(used, *TEST), set())
                # A cargo command that compiles nothing is no new build.
                self.assertEqual(self.trim_idle(full_after)["used"], "skipped, it is trimmed already")
        self.assertEqual(warnings_in(self.lines), [])
        # The worktree that had no build can still use the work of the donor.
        self.edit(new)
        start = time.time()
        self.assertEqual(sample.compiled(new, *TEST), {"app", "helper"})
        self.assertTrue(self.reused_objects(new, start))


class RefreshTest(CargoCase):
    def test_refresh_builds_the_saved_commands(self):
        self.assertEqual(cli.main(["build", self.donor, "--"] + list(TEST)), 0)
        source = self.new_worktree("source")
        self.edit(source)
        git(source, "commit", "-q", "-am", "two")
        git(self.donor, "remote", "add", "origin", self.donor)
        self.assertEqual(worktree.refresh(Toolchain(), self.donor, branch="source", log=self.lines.append), 0)
        self.assertIn("cargo test --no-run", self.lines)
        self.assertEqual(sample.run(self.donor)["text"], "text two, made")
        self.assertEqual(sample.compiled(self.donor, *TEST), set())


del CargoCase  # else unittest runs it too

if __name__ == "__main__":
    unittest.main()
