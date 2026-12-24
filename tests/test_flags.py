import json
import os
import tempfile
import unittest
from unittest import mock

from nap import flags, restore, status, swift

from .util import write


class SplitAndEnsure(unittest.TestCase):
    def test_dashes_and_build_tests_are_removed(self):
        self.assertEqual(flags.split_flags(["--", "--build-tests", "-Xswiftc", "-DX"]), ["-Xswiftc", "-DX"])

    def test_the_toolchain_decides_if_the_hashing_flag_is_there(self):
        other = ["-Xswiftc", "-DX"]
        self.assertEqual(flags.match_toolchain(other, True), other + flags.HASHING)
        self.assertEqual(flags.match_toolchain(other, False), other)
        for words in (flags.HASHING + other, other + flags.HASHING):
            with self.subTest(words=words):
                self.assertEqual(flags.match_toolchain(words, True), words)  # the order counts for the hash
                self.assertEqual(flags.match_toolchain(words, False), other)


class SaveLoad(unittest.TestCase):
    def test_round_trip(self):
        root = tempfile.mkdtemp()
        flags.save(root, flags.Settings(False, ["-Xswiftc", "-DX"]))
        self.assertEqual(flags.load(root), (False, ["-Xswiftc", "-DX"]))

    def test_missing_file(self):
        self.assertIsNone(flags.load(tempfile.mkdtemp()))

    def test_a_file_from_an_older_nap_still_loads(self):
        # The bytes that nap 0.3.0 wrote. Donors with this file exist, so the format must not change.
        text = '{\n "build_tests": false,\n "flags": [\n  "-c",\n  "release"\n ]\n}'
        root = tempfile.mkdtemp()
        os.makedirs(os.path.join(root, ".build"))
        write(flags.path(root), text, "w")
        settings = flags.load(root)
        self.assertEqual(settings, (False, ["-c", "release"]))
        self.assertEqual(settings.configuration, "release")
        flags.save(root, settings)
        with open(flags.path(root), encoding="utf-8") as f:
            self.assertEqual(json.load(f), json.loads(text))


class Decide(unittest.TestCase):
    """The one rule for the flags, the test targets and the hashing flag."""

    SAVED = flags.Settings(False, ["-Xswiftc", "-DOLD"])

    def test_the_first_build_has_no_flags_and_builds_the_tests(self):
        self.assertEqual(flags.decide(None, hashing=False), (True, []))

    def test_the_saved_settings_are_used_when_nothing_is_given(self):
        self.assertEqual(flags.decide(self.SAVED, hashing=False), self.SAVED)

    def test_given_flags_replace_the_saved_flags_and_the_saved_choice_of_tests(self):
        self.assertEqual(flags.decide(self.SAVED, ["--", "-Xswiftc", "-DX"], hashing=False), (True, ["-Xswiftc", "-DX"]))

    def test_an_explicit_choice_of_tests_wins(self):  # #12
        self.assertEqual(flags.decide(self.SAVED, None, True, hashing=False).build_tests, True)
        self.assertEqual(flags.decide(flags.Settings(True, []), None, False, hashing=False).build_tests, False)
        self.assertEqual(flags.decide(None, ["-Xswiftc", "-DX"], False, hashing=False).build_tests, False)

    def test_the_hashing_flag_is_added_to_all_flags(self):
        self.assertEqual(flags.decide(None, hashing=True).flags, flags.HASHING)
        self.assertEqual(flags.decide(None, ["-v"], hashing=True).flags, ["-v"] + flags.HASHING)
        self.assertEqual(flags.decide(self.SAVED, hashing=True).flags, self.SAVED.flags + flags.HASHING)


class Configuration(unittest.TestCase):
    """The flags alone decide the configuration, as in `swift build`."""

    def test_the_configuration_comes_from_the_flags(self):
        for words, expected in (
            ([], "debug"),
            (["-Xswiftc", "-DX"], "debug"),
            (["-c", "release"], "release"),
            (["-c=release"], "release"),
            (["--configuration", "release"], "release"),
            (["--configuration=release"], "release"),
            (["-Xswiftc", "-DX", "-c", "release", "-v"], "release"),
            (["-c", "release", "-c", "debug"], "debug"),  # the last one wins
            (["-Xswiftc", "-c", "release"], "debug"),  # `-c` is for swiftc
            (["-Xswiftc=-DX", "-c", "release"], "release"),
            (["-c"], "debug"),  # swift refuses this
        ):
            with self.subTest(flags=words):
                self.assertEqual(flags.Settings(True, words).configuration, expected)

    def test_a_folder_without_saved_flags_is_debug(self):
        self.assertEqual(flags.saved_configuration(tempfile.mkdtemp()), "debug")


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


def run_build(root, returncode=0, raw_flags=None, build_tests=None, hashing=False):
    """Run `swift.build` with a fake swift that exits with RETURNCODE. Return the swift command."""
    with mock.patch.object(swift.subprocess, "run", return_value=mock.Mock(returncode=returncode)) as run:
        swift.build(root, raw_flags, build_tests=build_tests, hashing=hashing)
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
        flags.save(root, flags.Settings(True, ["-Xswiftc", "-DOLD"]))
        run_build(root, 1, ["--no-such-flag"])
        self.assertEqual(flags.load(root), (True, ["-Xswiftc", "-DOLD"]))

    def test_the_build_runs_with_the_flags_that_were_given(self):
        command = run_build(tempfile.mkdtemp(), 0, ["-Xswiftc", "-DX"])
        self.assertEqual(command[-2:], ["-Xswiftc", "-DX"])


class BuildUsesTheRule(unittest.TestCase):
    """`build` runs with the settings from `flags.decide`, and saves them. `Decide` tests the rule itself."""

    def test_an_explicit_no_tests_wins_over_the_saved_choice(self):
        root = tempfile.mkdtemp()
        flags.save(root, flags.Settings(True, ["-Xswiftc", "-DX"]))
        command = run_build(root, build_tests=False)
        self.assertEqual(command, ["swift", "build", "--package-path", root, "-Xswiftc", "-DX"])
        self.assertEqual(flags.load(root), (False, ["-Xswiftc", "-DX"]))

    def test_a_build_with_a_newer_toolchain_adds_the_hashing_flag_to_the_saved_flags(self):
        root = tempfile.mkdtemp()
        flags.save(root, flags.Settings(True, ["-Xswiftc", "-DX"]))  # saved with Xcode 16
        self.assertEqual(run_build(root, hashing=True),
                         ["swift", "build", "--package-path", root, "--build-tests", "-Xswiftc", "-DX"] + flags.HASHING)
        self.assertEqual(flags.load(root), (True, ["-Xswiftc", "-DX"] + flags.HASHING))

    def test_a_build_with_an_older_toolchain_removes_the_hashing_flag_from_the_saved_flags(self):
        root = tempfile.mkdtemp()
        flags.save(root, flags.Settings(True, ["-Xswiftc", "-DX"] + flags.HASHING))  # saved with Xcode 26
        self.assertNotIn(flags.HASHING_FLAG, run_build(root, hashing=False))
        self.assertEqual(flags.load(root), (True, ["-Xswiftc", "-DX"]))

    def test_the_tests_run_with_the_flags_of_the_next_build(self):
        root = tempfile.mkdtemp()
        flags.save(root, flags.Settings(True, ["-Xswiftc", "-DX"]))  # saved with Xcode 16
        with mock.patch.object(swift.subprocess, "run") as run:
            swift.test(root, ["--filter", "A"], hashing=True)
        self.assertEqual(run.call_args.args[0],
                         ["swift", "test", "--package-path", root, "-Xswiftc", "-DX"] + flags.HASHING + ["--filter", "A"])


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

    def test_a_release_donor_is_a_problem_and_the_message_is_true(self):
        base = os.path.realpath(tempfile.mkdtemp())
        old, new = os.path.join(base, "wt-a"), os.path.join(base, "wt-b")
        os.makedirs(new)
        flags.save(old, flags.Settings(True, ["-c", "release"]))
        write(os.path.join(old, ".build", "release.yaml"), "commands:\n", "w")
        with mock.patch.object(swift, "supports_hashing", return_value=False):  # do not start swiftc
            text = "\n".join(status.status(old, new))
        self.assertIn("PROBLEM: OLD has no Swift module that compiles file by file", text)
        self.assertNotIn("does not exist", text)


if __name__ == "__main__":
    unittest.main()
