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
        # `restore` refuses a symlink as OLD/.build or NEW/.build. `status` must say so too.
        base = os.path.realpath(tempfile.mkdtemp())
        old, new = os.path.join(base, "wt-a"), os.path.join(base, "wt-b")
        os.makedirs(os.path.join(base, "elsewhere"))
        os.makedirs(old)
        os.makedirs(new)
        os.symlink(os.path.join(base, "elsewhere"), os.path.join(old, ".build"))
        os.symlink(os.path.join(base, "nowhere"), os.path.join(new, ".build"))  # a link to nothing
        with mock.patch.object(swift, "supports_hashing", return_value=False):
            lines = status.status(old, new)
        self.assertEqual(
            [line for line in lines if "symlink" in line],
            [
                "PROBLEM: OLD/.build is a symlink. `restore` needs a real folder.",
                "PROBLEM: NEW/.build is a symlink. `restore` needs a real folder.",
            ],
        )


if __name__ == "__main__":
    unittest.main()
