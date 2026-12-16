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


class BuildSavesFlags(unittest.TestCase):
    """`build` saves the flags after a build that worked, not before it."""

    def build(self, root, returncode, raw_flags=None):
        with mock.patch.object(swift.subprocess, "run", return_value=mock.Mock(returncode=returncode)) as run:
            swift.build(root, raw_flags, hashing=False)
        return run

    def test_a_build_that_worked_saves_the_flags(self):
        root = tempfile.mkdtemp()
        self.build(root, 0, ["-Xswiftc", "-DX"])
        self.assertEqual(flags.load(root), (True, ["-Xswiftc", "-DX"]))

    def test_a_build_that_failed_does_not_save_them(self):
        # swift may have failed because it does not know a flag. Then the saved flags would
        # make every later build, test and restore fail.
        root = tempfile.mkdtemp()
        self.build(root, 1, ["--no-such-flag"])
        self.assertIsNone(flags.load(root))

    def test_a_build_that_failed_keeps_the_old_flags(self):
        root = tempfile.mkdtemp()
        flags.save(root, True, ["-Xswiftc", "-DOLD"])
        self.build(root, 1, ["--no-such-flag"])
        self.assertEqual(flags.load(root), (True, ["-Xswiftc", "-DOLD"]))

    def test_the_build_runs_with_the_flags_that_were_given(self):
        run = self.build(tempfile.mkdtemp(), 0, ["-Xswiftc", "-DX"])
        self.assertEqual(run.call_args.args[0][-2:], ["-Xswiftc", "-DX"])


class RestoreWithoutFlags(unittest.TestCase):
    def test_old_without_saved_flags_is_an_error_that_says_so(self):
        base = os.path.realpath(tempfile.mkdtemp())
        old, new = os.path.join(base, "wt-a"), os.path.join(base, "wt-b")
        os.makedirs(os.path.join(old, ".build"))
        os.makedirs(new)
        with self.assertRaises(restore.RestoreError) as cm:
            restore.restore(old, new)
        self.assertIn("no saved flags", str(cm.exception))


class Status(unittest.TestCase):
    def test_status_does_not_promise_a_saving_from_the_file_count(self):
        base = os.path.realpath(tempfile.mkdtemp())
        old, new = os.path.join(base, "wt-a"), os.path.join(base, "wt-b")
        os.makedirs(old)
        os.makedirs(new)
        text = "\n".join(status.status(old, new))
        self.assertNotIn("expect a big saving", text)
        self.assertIn("no saved flags", text)


if __name__ == "__main__":
    unittest.main()
