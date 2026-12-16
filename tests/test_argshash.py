import hashlib
import unittest

from nap import argshash
from nap.options import Table

TABLE = Table()


class ShellEscape(unittest.TestCase):
    def test_plain_text_stays(self):
        self.assertEqual(argshash.shell_escape("abc-1/x.y:z,w=v+@%_"), "abc-1/x.y:z,w=v+@%_")

    def test_space_is_quoted(self):
        self.assertEqual(argshash.shell_escape("a b"), "'a b'")

    def test_single_quote_is_escaped(self):
        self.assertEqual(argshash.shell_escape("it's"), "'it'\\''s'")

    def test_non_ascii_is_quoted(self):
        self.assertEqual(argshash.shell_escape("é"), "'é'")

    def test_empty_stays_empty(self):
        self.assertEqual(argshash.shell_escape(""), "")


class Parse(unittest.TestCase):
    def test_separate_option(self):
        self.assertEqual(argshash.parse(TABLE, ["-module-name", "M"]), [("-module-name", "separate", "M")])

    def test_joined_or_separate_both_forms(self):
        a = argshash.parse(TABLE, ["-I/x"])
        b = argshash.parse(TABLE, ["-I", "/x"])
        self.assertEqual(a, b)
        self.assertEqual(argshash.describe(a[0]), "-I /x")

    def test_longest_prefix_wins(self):
        # `-DDEBUG` is `-D` with the argument DEBUG, not an unknown option.
        self.assertEqual(argshash.parse(TABLE, ["-DDEBUG"]), [("-D", "joinedOrSeparate", "DEBUG")])

    def test_unknown_option_is_an_error(self):
        with self.assertRaises(argshash.ParseError):
            argshash.parse(TABLE, ["-this-option-does-not-exist"])

    def test_missing_argument_is_an_error(self):
        with self.assertRaises(argshash.ParseError):
            argshash.parse(TABLE, ["-module-name"])

    def test_inputs(self):
        self.assertEqual(argshash.parse(TABLE, ["a.swift"]), [("<input>", "input", "a.swift")])


class HashInput(unittest.TestCase):
    def test_inputs_are_not_hashed(self):
        self.assertEqual(argshash.hash_input(TABLE, ["a.swift", "-c", "b.swift"]), "-c")

    def test_options_without_effect_are_skipped(self):
        self.assertEqual(argshash.hash_input(TABLE, ["-v", "-j4", "-incremental", "-Onone"]), "-Onone")

    def test_order_matters(self):
        self.assertNotEqual(argshash.hash_input(TABLE, ["-c", "-Onone"]), argshash.hash_input(TABLE, ["-Onone", "-c"]))

    def test_options_are_joined_without_separator(self):
        self.assertEqual(argshash.hash_input(TABLE, ["-module-name", "M", "-c"]), "-module-name M-c")

    def test_driver_prefix_comes_first(self):
        text = argshash.hash_input(TABLE, ["-c"], driver_path="/t/swift-driver")
        self.assertEqual(text, "-Xfrontend -new-driver-path-Xfrontend /t/swift-driver-c")

    def test_hash_is_sha256_of_the_text(self):
        args = ["-module-name", "M", "-c"]
        self.assertEqual(
            argshash.compute_hash(TABLE, args, "/t/swift-driver"),
            hashlib.sha256(argshash.hash_input(TABLE, args, "/t/swift-driver").encode()).hexdigest(),
        )


class MoveArgs(unittest.TestCase):
    def test_root_and_package_name_move(self):
        args = ["-I", "/r/wt-b/.build/Modules", "-package-name", "wt_b", "-sdk", "/sdk"]
        self.assertEqual(
            argshash.move_args(args, "/r/wt-b", "/r/wt-a", "wt_a"),
            ["-I", "/r/wt-a/.build/Modules", "-package-name", "wt_a", "-sdk", "/sdk"],
        )

    def test_without_a_package_name_the_option_stays(self):
        args = ["-I", "/r/wt-b/.build/Modules", "-package-name", "wt_b"]
        self.assertEqual(
            argshash.move_args(args, "/r/wt-b", "/r/wt-a"),
            ["-I", "/r/wt-a/.build/Modules", "-package-name", "wt_b"],
        )

    def test_moved_command_line_has_the_hash_of_the_original(self):
        def command(root, package):
            return ["-module-name", "M", "-I", root + "/.build/Modules", "-package-name", package]

        old, new = command("/r/wt-a", "wt_a"), command("/r/wt.b", "wt_b")  # SwiftPM turns "wt.b" into "wt_b"
        moved = argshash.move_args(new, "/r/wt.b", "/r/wt-a", "wt_a")
        self.assertEqual(argshash.compute_hash(TABLE, moved), argshash.compute_hash(TABLE, old))
        self.assertNotEqual(argshash.compute_hash(TABLE, new), argshash.compute_hash(TABLE, old))

    def test_a_changed_flag_changes_the_hash_after_the_move(self):
        base = ["-module-name", "M", "-I", "/r/wt-b/x"]
        moved = argshash.move_args(base + ["-DEXTRA"], "/r/wt-b", "/r/wt-a")
        original = ["-module-name", "M", "-I", "/r/wt-a/x"]
        self.assertNotEqual(argshash.compute_hash(TABLE, moved), argshash.compute_hash(TABLE, original))


class PackageName(unittest.TestCase):
    def test_the_value_comes_from_the_command_line(self):
        self.assertEqual(argshash.package_name(["-module-name", "M", "-package-name", "wt_b", "-c"]), "wt_b")

    def test_no_option_gives_none(self):
        self.assertIsNone(argshash.package_name(["-module-name", "M", "-c"]))

    def test_an_option_without_a_value_gives_none(self):
        self.assertIsNone(argshash.package_name(["-c", "-package-name"]))


if __name__ == "__main__":
    unittest.main()
