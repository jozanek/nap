"""`nap build` for a cargo project: the saved commands. No cargo is needed."""
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from nap.cargo import build, project, trim

from . import cargo_fake as fake
from .util import hide_cargo_settings, put

TEST = ["test", "--no-run"]
CLIPPY = ["clippy", "--all-targets"]


class Build(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        hide_cargo_settings(self, os.path.join(self.root, "home"))
        self.target = os.path.join(self.root, "target")
        fake.make_project(self.root)
        fake.make_build(self.root)
        self.calls, self.failing = [], None
        for module, name, replacement in ((subprocess, "run", self.cargo), (trim, "trim", self.trim)):
            patch = mock.patch.object(module, name, side_effect=replacement)
            patch.start()
            self.addCleanup(patch.stop)

    def cargo(self, args, cwd):
        """This runs in place of `subprocess.run`. It compiles nothing."""
        self.assertEqual((args[0], cwd), ("cargo", self.root))
        self.calls.append(args[1:])
        return mock.Mock(returncode=101 if args[1:] == self.failing else 0)

    def trim(self, root, keep_incremental, log):
        self.assertTrue(keep_incremental)
        self.calls.append("trim")
        return []

    def build(self, command=None):
        """Return the exit code and what ran."""
        self.calls = []
        code = build.build(self.root, command, log=lambda *_: None)
        return code, self.calls

    def test_a_command_is_saved_and_runs_again(self):
        self.assertEqual(self.build(TEST), (0, [TEST, "trim"]))
        self.assertEqual(self.build(CLIPPY), (0, [CLIPPY, "trim"]))
        self.assertEqual(self.build(), (0, [TEST, CLIPPY, "trim"]))

    def test_a_command_replaces_the_saved_one_with_the_same_name(self):
        for command in (TEST, CLIPPY, ["+nightly", "--locked", "test", "--lib"]):
            self.build(command)
        self.assertEqual(build.load(self.root).commands, [CLIPPY, ["+nightly", "--locked", "test", "--lib"]])

    def test_a_failed_command_is_not_saved(self):
        self.build(TEST)
        self.failing = CLIPPY
        self.assertEqual(self.build(CLIPPY), (101, [CLIPPY]))
        self.assertEqual(build.load(self.root).commands, [TEST])

    def test_after_a_failed_command_the_next_one_does_not_run(self):
        self.build(TEST)
        self.build(CLIPPY)
        self.failing = TEST
        self.assertEqual(self.build(), (101, [TEST]))

    def test_a_command_that_builds_nothing_is_refused(self):
        # `nap refresh` would run it again.
        for command in (["publish"], ["+nightly", "run"], ["--version"]):
            with self.subTest(command), self.assertRaisesRegex(project.CargoError, "is no build command"):
                self.build(command)
            self.assertEqual(self.calls, [])

    def test_without_a_saved_command_the_user_must_give_one(self):
        with self.assertRaisesRegex(project.CargoError, "nap build %s -- test --no-run" % self.root):
            self.build()
        put(os.path.join(self.target, "nap.json"), '{"commands": [["te')  # a killed nap can leave this
        with self.assertRaisesRegex(project.CargoError, "no saved cargo commands"):
            self.build()

    def test_a_build_in_another_folder_is_an_error(self):
        shutil.rmtree(self.target)
        with self.assertRaisesRegex(project.CargoError, "cargo did not build in %s.* CARGO_TARGET_DIR" % self.target):
            self.build(TEST)

    def test_with_a_new_wrapper_the_own_packages_compile_again_one_time(self):
        def packages():
            return sorted(os.listdir(os.path.join(self.target, "debug", "build")))

        self.build(TEST)
        self.assertEqual((packages(), build.load(self.root).wrapper), (["app", "dep", "helper"], False))
        put(os.path.join(self.root, ".cargo", "config.toml"), '[build]\nrustc-wrapper = "%s"\n' % project.WRAPPER)
        self.build()
        self.assertEqual((packages(), build.load(self.root).wrapper), (["dep"], True))
        fake.make_build(self.root)  # what the real cargo does
        self.build()
        self.assertEqual(packages(), ["app", "dep", "helper"])


if __name__ == "__main__":
    unittest.main()
