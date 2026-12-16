"""`fix_hashes` on a made-up build folder (no Swift needed)."""
import json
import os
import tempfile
import unittest

from nap import argshash, restore
from nap.options import Table

from .util import copy, read, write

TABLE = Table()
SWIFTC = "/t/usr/bin/swiftc"
# The `-package-name` that SwiftPM (Swift 6.3) gave to these folder names.
# We read them from real manifests, we did not compute them.
PACKAGE_NAMES = {
    "wt-a": "wt_a",
    "wt-b": "wt_b",
    "wt.b": "wt_b",
    "Wt.A-b": "wt_a_b",
    "with space": "with_space",
    "x+y": "x_y",
    "1wt-b": "_wt_b",
    "12-ab": "_2_ab",
    "wt-é": "wt_é",
}


def make_root(base, name, extra=()):
    root = os.path.join(base, name)
    build = os.path.join(root, ".build", "debug", "M.build")
    os.makedirs(build)
    args = [
        "-module-name", "M",
        "-output-file-map", build + "/output-file-map.json",
        "-incremental", "-c", "@" + build + "/sources",
        "-I", root + "/.build/debug/Modules",
        "-package-name", PACKAGE_NAMES[name],
        "-enable-incremental-file-hashing",
    ] + list(extra)
    write(os.path.join(root, ".build", "debug.yaml"),
          'commands:\n  "C.M":\n    tool: shell\n    args: %s\n' % json.dumps([SWIFTC] + args), "w")
    return root, args


def priors_of(root):
    return os.path.join(root, ".build", "debug", "M.build", "primary.priors")


def write_priors(root, args):
    """A build record: some bytes, a file hash, and the arguments hash."""
    h = argshash.compute_hash(TABLE, args, argshash.swift_driver_path(SWIFTC))
    write(priors_of(root), b"DDEP\x00" + b"f" * 64 + b"\x01" + h.encode() + b"\x02tail")
    return h


class FixHashes(unittest.TestCase):
    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp())

    def clone_record(self, old, new):
        """What `restore` does: NEW gets a copy of OLD's build record."""
        copy(priors_of(old), priors_of(new))

    def test_same_command_line_in_a_new_folder_is_patched(self):
        old, old_args = make_root(self.base, "wt-a")
        new, new_args = make_root(self.base, "wt-b")
        old_hash = write_priors(old, old_args)
        self.clone_record(old, new)
        self.assertEqual(restore.fix_hashes(old, new, TABLE), [("M", "patched")])
        new_hash = argshash.compute_hash(TABLE, new_args, argshash.swift_driver_path(SWIFTC))
        data = read(priors_of(new))
        self.assertEqual(data.count(new_hash.encode()), 1)
        self.assertEqual(data.count(old_hash.encode()), 0)
        self.assertEqual(restore.fix_hashes(old, new, TABLE), [("M", "already right")])

    def test_folder_names_that_swiftpm_changes_are_patched(self):
        for name in ("wt.b", "Wt.A-b", "with space", "x+y", "1wt-b", "12-ab", "wt-é"):
            with self.subTest(new=name):
                base = os.path.realpath(tempfile.mkdtemp())
                old, old_args = make_root(base, "wt-a")
                new, _ = make_root(base, name)
                write_priors(old, old_args)
                self.clone_record(old, new)
                self.assertEqual(restore.fix_hashes(old, new, TABLE), [("M", "patched")])

    def test_a_donor_folder_that_swiftpm_changed_is_patched(self):
        base = os.path.realpath(tempfile.mkdtemp())
        old, old_args = make_root(base, "Wt.A-b")
        new, _ = make_root(base, "wt-b")
        write_priors(old, old_args)
        self.clone_record(old, new)
        self.assertEqual(restore.fix_hashes(old, new, TABLE), [("M", "patched")])

    def test_dry_run_changes_nothing(self):
        old, old_args = make_root(self.base, "wt-a")
        new, _ = make_root(self.base, "wt-b")
        write_priors(old, old_args)
        self.clone_record(old, new)
        before = read(priors_of(new))
        self.assertEqual(restore.fix_hashes(old, new, TABLE, dry_run=True), [("M", "patched")])
        self.assertEqual(read(priors_of(new)), before)

    def test_a_changed_flag_leaves_the_record_alone(self):
        old, old_args = make_root(self.base, "wt-a")
        new, _ = make_root(self.base, "wt-b", extra=["-DEXTRA"])
        write_priors(old, old_args)
        self.clone_record(old, new)
        before = read(priors_of(new))
        self.assertEqual(restore.fix_hashes(old, new, TABLE), [("M", "command line changed")])
        self.assertEqual(read(priors_of(new)), before)

    def test_unknown_option_is_reported(self):
        old, _ = make_root(self.base, "wt-a")
        new, _ = make_root(self.base, "wt-b", extra=["-no-such-option-xyz"])
        write(priors_of(new), b"x")
        self.assertEqual(restore.fix_hashes(old, new, TABLE), [("M", "unknown option")])

    def test_missing_record(self):
        old, _ = make_root(self.base, "wt-a")
        new, _ = make_root(self.base, "wt-b")
        self.assertEqual(restore.fix_hashes(old, new, TABLE), [("M", "no build record")])


class Checks(unittest.TestCase):
    def test_different_length_is_refused(self):
        base = os.path.realpath(tempfile.mkdtemp())
        old, _ = make_root(base, "wt-a")
        new = os.path.join(base, "wt-bb")
        os.makedirs(new)
        with self.assertRaises(restore.RestoreError):
            restore.restore(old, new, ["-Xswiftc", "-DX"], hashing=False)

    def test_same_characters_but_different_bytes_is_refused_before_anything_is_copied(self):
        base = os.path.realpath(tempfile.mkdtemp())
        old, _ = make_root(base, "wt-é")  # 4 characters, 5 bytes
        new = os.path.join(base, "wt-b")  # 4 characters, 4 bytes
        os.makedirs(new)
        with self.assertRaisesRegex(restore.RestoreError, r"differ in length \(\d+ and \d+ bytes\)"):
            restore.restore(old, new, ["-Xswiftc", "-DX"], hashing=False)
        self.assertFalse(os.path.exists(os.path.join(new, ".build")))

    def test_a_symlinked_build_folder_in_old_is_refused(self):
        base = os.path.realpath(tempfile.mkdtemp())
        old, _ = make_root(base, "wt-a")
        elsewhere = os.path.join(base, "elsewhere")
        os.rename(os.path.join(old, ".build"), elsewhere)
        os.symlink(elsewhere, os.path.join(old, ".build"))
        new = os.path.join(base, "wt-b")
        os.makedirs(new)
        with self.assertRaisesRegex(restore.RestoreError, "symlink"):
            restore.restore(old, new, ["-Xswiftc", "-DX"], hashing=False)
        self.assertFalse(os.path.lexists(os.path.join(new, ".build")))

    def test_a_symlinked_build_folder_in_new_is_refused(self):
        base = os.path.realpath(tempfile.mkdtemp())
        old, _ = make_root(base, "wt-a")
        new = os.path.join(base, "wt-b")
        os.makedirs(new)
        os.symlink(os.path.join(base, "nowhere"), os.path.join(new, ".build"))  # a link to nothing
        with self.assertRaisesRegex(restore.RestoreError, "symlink"):
            restore.restore(old, new, ["-Xswiftc", "-DX"], hashing=False)
        self.assertFalse(os.path.exists(os.path.join(base, "nowhere")))

    def test_old_build_without_the_hashing_flag_is_a_problem(self):
        base = os.path.realpath(tempfile.mkdtemp())
        old, _ = make_root(base, "wt-a")
        path = os.path.join(old, ".build", "debug.yaml")
        write(path, read(path, "r").replace("-enable-incremental-file-hashing", "-Onone"), "w")
        self.assertTrue(restore.check_old_build(old, hashing=True))
        # A toolchain without file hashing does not need the flag.
        self.assertEqual(restore.check_old_build(old, hashing=False), [])

    def test_a_folder_without_a_manifest_is_a_problem(self):
        old = tempfile.mkdtemp()
        problems = restore.check_old_build(old, hashing=False)
        self.assertEqual(len(problems), 1)
        self.assertIn("debug.yaml does not exist", problems[0])
        self.assertIn("release.yaml does not exist", restore.check_old_build(old, "release", hashing=False)[0])

    def test_a_file_in_place_of_old_is_a_problem(self):
        old = os.path.join(tempfile.mkdtemp(), "a-file")
        write(old, "x", "w")
        self.assertIn("does not exist", restore.check_old_build(old, hashing=False)[0])

    def test_a_manifest_without_swift_compile_commands_is_a_problem(self):
        old = tempfile.mkdtemp()
        os.makedirs(os.path.join(old, ".build"))
        write(os.path.join(old, ".build", "debug.yaml"), "commands:\n", "w")
        self.assertEqual(restore.check_old_build(old, hashing=False), ["no Swift compile commands in the manifest"])


if __name__ == "__main__":
    unittest.main()
