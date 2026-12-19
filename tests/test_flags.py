import os
import tempfile
import unittest
from unittest import mock

from nap import flags, restore, status, swift


class SplitAndEnsure(unittest.TestCase):
    def test_dashes_and_build_tests_are_removed(self):
        self.assertEqual(flags.split_flags(["--", "--build-tests", "-Xswiftc", "-DX"]), ["-Xswiftc", "-DX"])

    def test_hashing_flag_is_added_once(self):
        once = flags.ensure_hashing(["-Xswiftc", "-DX"])
        self.assertEqual(once, ["-Xswiftc", "-DX", "-Xswiftc", "-enable-incremental-file-hashing"])
        self.assertEqual(flags.ensure_hashing(once), once)


class SaveLoad(unittest.TestCase):
    def test_round_trip(self):
        root = tempfile.mkdtemp()
        flags.save(root, False, ["-Xswiftc", "-DX"])
        self.assertEqual(flags.load(root), (False, ["-Xswiftc", "-DX"]))

    def test_missing_file(self):
        self.assertIsNone(flags.load(tempfile.mkdtemp()))


class Commands(unittest.TestCase):
    def test_build_command(self):
        self.assertEqual(swift.build_command("/r", ["-DX"]), ["swift", "build", "--package-path", "/r", "--build-tests", "-DX"])
        self.assertEqual(swift.build_command("/r", [], build_tests=False), ["swift", "build", "--package-path", "/r"])

    def test_test_command_has_no_build_tests_flag(self):
        self.assertEqual(swift.test_command("/r", ["-DX"], ["--filter", "A"]),
                         ["swift", "test", "--package-path", "/r", "-DX", "--filter", "A"])

    def test_test_needs_saved_flags(self):
        with self.assertRaises(swift.NoFlagsError):
            swift.test(tempfile.mkdtemp())


def run_build(root, returncode=0, raw_flags=None, build_tests=None):
    """Run `swift.build` with a fake swift that exits with RETURNCODE. Return the swift command."""
    with mock.patch.object(swift.subprocess, "run", return_value=mock.Mock(returncode=returncode)) as run:
        swift.build(root, raw_flags, build_tests=build_tests, hashing=False)
    return run.call_args.args[0]


class BuildSavesFlags(unittest.TestCase):
    """`build` saves the flags after a build that worked, not before it."""

    def test_a_build_that_worked_saves_the_flags(self):
        root = tempfile.mkdtemp()
        run_build(root, 0, ["-Xswiftc", "-DX"])
        self.assertEqual(flags.load(root), (True, ["-Xswiftc", "-DX"]))

    def test_a_build_that_failed_does_not_save_them(self):
        # swift may have failed because it does not know a flag. Then the saved flags would
        # make every later build, test and restore fail.
        root = tempfile.mkdtemp()
        run_build(root, 1, ["--no-such-flag"])
        self.assertIsNone(flags.load(root))

    def test_a_build_that_failed_keeps_the_old_flags(self):
        root = tempfile.mkdtemp()
        flags.save(root, True, ["-Xswiftc", "-DOLD"])
        run_build(root, 1, ["--no-such-flag"])
        self.assertEqual(flags.load(root), (True, ["-Xswiftc", "-DOLD"]))

    def test_the_build_runs_with_the_flags_that_were_given(self):
        command = run_build(tempfile.mkdtemp(), 0, ["-Xswiftc", "-DX"])
        self.assertEqual(command[-2:], ["-Xswiftc", "-DX"])


class BuildNoTests(unittest.TestCase):
    """An explicit `--no-tests` wins over the saved choice (#12). Without it, the saved choice is used."""

    def build(self, saved_tests, build_tests=None):
        """Build a root with saved flags. Return the swift command and the flags saved after it."""
        root = tempfile.mkdtemp()
        flags.save(root, saved_tests, ["-Xswiftc", "-DX"])
        return run_build(root, build_tests=build_tests), flags.load(root)

    def test_an_explicit_no_tests_wins_over_the_saved_choice(self):
        command, saved = self.build(saved_tests=True, build_tests=False)
        self.assertNotIn("--build-tests", command)
        self.assertEqual(saved, (False, ["-Xswiftc", "-DX"]))

    def test_without_the_option_the_saved_choice_is_used(self):
        self.assertIn("--build-tests", self.build(saved_tests=True)[0])
        self.assertNotIn("--build-tests", self.build(saved_tests=False)[0])

    def test_a_first_build_builds_the_tests(self):
        self.assertIn("--build-tests", run_build(tempfile.mkdtemp()))


class RestoreWithoutFlags(unittest.TestCase):
    def test_old_without_saved_flags_is_an_error_that_says_so(self):
        base = os.path.realpath(tempfile.mkdtemp())
        old, new = os.path.join(base, "wt-a"), os.path.join(base, "wt-b")
        os.makedirs(os.path.join(old, ".build"))
        os.makedirs(new)
        with self.assertRaises(restore.RestoreError) as cm:
            restore.restore(old, new, hashing=False)
        self.assertIn("no saved flags", str(cm.exception))


class Status(unittest.TestCase):
    def test_status_does_not_promise_a_saving_from_the_file_count(self):
        base = os.path.realpath(tempfile.mkdtemp())
        old, new = os.path.join(base, "wt-a"), os.path.join(base, "wt-b")
        os.makedirs(old)
        os.makedirs(new)
        with mock.patch.object(swift, "supports_hashing", return_value=False):  # do not start swiftc
            text = "\n".join(status.status(old, new))
        self.assertNotIn("expect a big saving", text)
        self.assertIn("no saved flags", text)

    def test_a_symlinked_build_folder_is_a_problem(self):
        # `restore` refuses a symlink as OLD/.build or NEW/.build. `status` must say so too, in the same words
        # (the advice differs: OLD needs a real folder, and NEW needs no `.build`).
        base = os.path.realpath(tempfile.mkdtemp())
        old, new = os.path.join(base, "wt-a"), os.path.join(base, "wt-b")
        os.makedirs(os.path.join(base, "elsewhere"))
        os.makedirs(old)
        os.makedirs(new)
        os.symlink(os.path.join(base, "elsewhere"), os.path.join(old, ".build"))
        os.symlink(os.path.join(base, "nowhere"), os.path.join(new, ".build"))  # a link to nothing
        with mock.patch.object(swift, "supports_hashing", return_value=False):
            lines = status.status(old, new)
        problems = [line for line in lines if "symlink" in line]
        self.assertEqual(len(problems), 2, lines)
        self.assertEqual(problems[0], "PROBLEM: %s/.build is a symlink. Use a real folder." % old)
        self.assertTrue(problems[1].startswith("PROBLEM: %s/.build is a symlink. Remove it." % new), problems[1])

    def test_a_symlink_is_reported_once_when_old_and_new_are_the_same_folder(self):
        base = os.path.realpath(tempfile.mkdtemp())
        folder = os.path.join(base, "wt-a")
        os.makedirs(folder)
        os.symlink(os.path.join(base, "nowhere"), os.path.join(folder, ".build"))
        with mock.patch.object(swift, "supports_hashing", return_value=False):
            lines = status.status(folder, folder)
        self.assertEqual(len([line for line in lines if "symlink" in line]), 1, lines)


if __name__ == "__main__":
    unittest.main()
