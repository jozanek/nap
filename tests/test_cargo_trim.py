"""`nap trim` for a cargo project, with real APFS files. No cargo is needed."""
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from nap.cargo import apfs, project, trim

from .util import put, read, warnings_in, write

TEXT = "a compiler writes the same words many times. " * 5000  # 220 KB, and small when compressed
MIB = 2**20


class WithBuild(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.debug = os.path.join(self.root, "target", "debug")
        for name in project.CARGO_LOCKS:
            self.file(name, "")
        self.lines = []

    def file(self, name, text=TEXT):
        """Make a file in `target/debug`. Return its path."""
        return put(os.path.join(self.debug, name), text)

    def trim(self, **kwargs):
        """Return the savings as a dict."""
        return {saving.what: saving for saving in trim.trim(self.root, log=self.lines.append, **kwargs)}

    def compressed(self, **kwargs):
        return self.trim(**kwargs)["compressed files"]

    def assertCompressed(self, *paths, expected=True):
        for path in paths:
            self.assertEqual(apfs.is_compressed(os.stat(path)), expected, path)


class Compress(WithBuild):
    def test_the_bytes_the_time_and_the_mode_stay(self):
        path = self.file("build/dep/1/out/libdep.rlib")
        os.chmod(path, 0o755)
        os.utime(path, ns=(1_000_000_001, 2_000_000_002))
        saving = self.compressed()
        self.assertCompressed(path)
        self.assertEqual(read(path, "r"), TEXT)
        st = os.stat(path)
        self.assertEqual((st.st_mtime_ns, stat.S_IMODE(st.st_mode)), (2_000_000_002, 0o755))
        self.assertGreaterEqual(saving.before, len(TEXT))
        self.assertEqual(saving.after, st.st_blocks * 512)
        self.assertLess(saving.after, saving.before / 4)
        self.assertEqual((warnings_in(self.lines), os.listdir(os.path.join(self.root, "target"))), ([], ["debug"]))

    def test_a_second_trim_finds_nothing(self):
        self.file("build/dep/1/out/libdep.rlib")
        self.compressed()
        self.assertEqual(self.compressed()[1:], (0, 0))

    def test_a_hard_link_stays_a_hard_link(self):
        one = self.file("build/app/1/out/app-1")
        two = os.path.join(self.debug, "app")
        os.link(one, two)
        self.assertLess(self.compressed().before, len(TEXT) * 1.5)  # the data counts one time
        self.assertCompressed(one, two)
        self.assertTrue(os.path.samefile(one, two))

    def test_a_program_and_its_clone_in_the_build_count_one_time(self):
        # On macOS, cargo clones a program to `target/debug`. APFS says that neither file has private data.
        one = self.file("build/app/1/out/app-1")
        two = os.path.join(self.debug, "app")
        apfs.clone(one, two)
        self.assertEqual(apfs.sharing(one).private, 0)
        saving = self.compressed()
        self.assertGreaterEqual(saving.before, len(TEXT))
        self.assertLess(saving.before, len(TEXT) * 1.5)
        self.assertCompressed(one, two)
        self.assertEqual([read(path, "r") for path in (one, two)], [TEXT, TEXT])

    def test_each_clone_keeps_its_own_time_and_mode(self):
        one = self.file("build/app/1/out/app-1")
        two = os.path.join(self.debug, "app")
        apfs.clone(one, two)
        for path, mode, time in ((one, 0o644, 1_000_000_001), (two, 0o755, 2_000_000_002)):
            os.chmod(path, mode)
            os.utime(path, ns=(time, time))
        self.compressed()
        self.assertCompressed(one, two)
        states = [os.stat(path) for path in (one, two)]
        self.assertEqual([(stat.S_IMODE(st.st_mode), st.st_mtime_ns) for st in states],
                         [(0o644, 1_000_000_001), (0o755, 2_000_000_002)])

    def test_a_file_that_another_worktree_shares_stays(self):
        # A compressed copy would take more space, because the blocks of the other worktree stay.
        path = self.file("build/dep/1/out/libdep.rlib")
        apfs.clone(path, os.path.join(self.root, "in another worktree"))
        self.assertEqual(self.compressed()[1:], (0, 0))
        self.assertCompressed(path, expected=False)

    def test_a_file_that_does_not_get_smaller_stays(self):
        path = self.file("build/dep/1/out/libdep.rlib", "")
        write(path, os.urandom(len(TEXT)))
        inode = os.stat(path).st_ino
        saving = self.compressed()
        self.assertEqual(saving.after, saving.before)
        self.assertEqual(os.stat(path).st_ino, inode)

    def test_a_small_file_stays(self):
        path = self.file("build/dep/1/fingerprint/state", "x" * 5000)
        self.assertEqual(self.compressed()[1:], (0, 0))
        self.assertCompressed(path, expected=False)

    def test_a_link_and_its_file_stay(self):
        outside = put(os.path.join(self.root, "outside"), TEXT)
        os.makedirs(os.path.join(self.debug, "build"))
        os.symlink(outside, os.path.join(self.debug, "build", "link"))
        self.assertEqual(self.compressed()[1:], (0, 0))
        self.assertTrue(os.path.islink(os.path.join(self.debug, "build", "link")))
        self.assertCompressed(outside, expected=False)

    def test_a_file_that_changes_meanwhile_keeps_the_new_data(self):
        path = self.file("build/dep/1/out/libdep.rlib")
        real = apfs.compress

        def compress(source, target):
            real(source, target)
            write(path, "new", "w")

        with mock.patch.object(apfs, "compress", side_effect=compress):
            self.compressed()
        self.assertEqual(read(path, "r"), "new")

    def test_an_error_is_a_warning_and_the_other_files_go_on(self):
        good, bad = self.file("build/a/1/out/good"), self.file("build/b/1/out/bad")
        real = apfs.compress

        def compress(source, target):
            if source == bad:
                raise OSError("the disk is full")
            real(source, target)

        with mock.patch.object(apfs, "compress", side_effect=compress):
            self.compressed()
        self.assertCompressed(good)
        self.assertCompressed(bad, expected=False)
        self.assertEqual(read(bad, "r"), TEXT)
        self.assertEqual(warnings_in(self.lines),
                         ["warning: 1 files stay as they are. The first error: the disk is full"])

    def test_the_folder_of_a_killed_trim_goes_away(self):
        put(os.path.join(self.root, "target", trim.TEMPORARY, "7"), TEXT)
        self.compressed()
        self.assertEqual(os.listdir(os.path.join(self.root, "target")), ["debug"])


class Incremental(WithBuild):
    def test_the_incremental_data_goes(self):
        self.file("incremental/app-1/s-1/dep-graph.bin")
        saving = self.trim()["incremental data"]
        self.assertGreaterEqual(saving.before, len(TEXT))
        self.assertEqual(saving.after, 0)
        self.assertFalse(os.path.exists(os.path.join(self.debug, "incremental")))

    def test_keep_incremental_compresses_it(self):
        path = self.file("incremental/app-1/s-1/dep-graph.bin")
        savings = self.trim(keep_incremental=True)
        self.assertNotIn("incremental data", savings)
        self.assertCompressed(path)

    def test_data_that_a_file_outside_still_needs_does_not_count(self):
        # rustc makes a hard link in its incremental data for each object file.
        path = self.file("build/app/1/out/app.o")
        os.makedirs(os.path.join(self.debug, "incremental"))
        os.link(path, os.path.join(self.debug, "incremental", "1.o"))
        self.assertEqual(self.trim()["incremental data"].before, 0)
        self.assertCompressed(path)


class UnusedObjects(WithBuild):
    def trim_objects(self, used, **kwargs):
        with mock.patch.object(trim, "_objects_of_programs", return_value=set(used)):
            return self.trim(**kwargs)["unused object files"]

    def test_an_object_file_that_no_program_names_goes(self):
        used, unused = self.file("build/app/1/out/a.1.rcgu.o"), self.file("build/app/1/out/a.2.rcgu.o")
        library = self.file("build/app/1/out/libapp.rlib")
        saving = self.trim_objects(["a.1.rcgu.o"])
        self.assertEqual([os.path.exists(path) for path in (used, unused, library)], [True, False, True])
        self.assertGreaterEqual(saving.before, len(TEXT))
        self.assertLess(saving.before, len(TEXT) * 1.5)

    def test_an_object_file_that_the_incremental_data_holds_too_stays(self):
        # To delete one of two hard links frees nothing.
        path = self.file("build/app/1/out/a.1.rcgu.o")
        os.makedirs(os.path.join(self.debug, "incremental"))
        os.link(path, os.path.join(self.debug, "incremental", "1.o"))
        self.trim_objects([], keep_incremental=True)
        self.assertTrue(os.path.exists(path))
        self.trim_objects([])
        self.assertFalse(os.path.exists(path))

    def test_the_debug_map_of_a_program_names_its_object_files(self):
        self.file("build/app/1/out/a.1.rcgu.o")
        self.file("build/app/1/out/a.2.rcgu.o")
        program = self.file("app", "a small program")
        os.chmod(program, 0o755)
        debug_map = ("0000000000000000 - 00 0000    SO /w/src/main.rs\n"
                     "0000000069400000 - 00 0001   OSO /w/target/debug/build/app/1/out/a.2.rcgu.o\n"
                     "0000000069400000 - 00 0001   OSO /w/target/debug/build/dep/1/out/libdep.rlib(dep.1.rcgu.o)\n")
        with mock.patch.object(subprocess, "run", return_value=mock.Mock(returncode=0, stdout=debug_map)) as run:
            self.trim(dry_run=True)
            run.assert_called_once()
            self.assertEqual(run.call_args[0][0], ["nm", "-ap", program])
            with mock.patch.object(trim, "MIN_SIZE", MIB):  # compress nothing
                self.trim()
        self.assertEqual(os.listdir(os.path.join(self.debug, "build", "app", "1", "out")), ["a.2.rcgu.o"])


class Report(WithBuild):
    def test_a_dry_run_changes_nothing(self):
        self.file("incremental/app-1/s-1/dep-graph.bin")
        self.file("build/app/1/out/a.1.rcgu.o")
        self.file("build/dep/1/out/libdep.rlib")

        def state():
            return {os.path.join(folder, name): os.stat(os.path.join(folder, name))
                    for folder, _, names in os.walk(self.root) for name in names}

        before = state()
        savings = self.trim(dry_run=True)
        self.assertEqual({path: st.st_mtime_ns for path, st in state().items()},
                         {path: st.st_mtime_ns for path, st in before.items()})
        self.assertTrue(all(saving.before >= len(TEXT) for saving in savings.values()), savings)
        self.assertIsNone(savings["compressed files"].after)

    def test_the_lines_for_a_person(self):
        savings = [trim.Saving("incremental data", 3 * MIB, 0), trim.Saving("compressed files", 10 * MIB, 4 * MIB)]
        self.assertEqual(trim.report(savings), [
            "incremental data          3.0 MiB -> 0.0 MiB",
            "compressed files         10.0 MiB -> 4.0 MiB",
            "9.0 MiB freed"])
        savings[1] = trim.Saving("compressed files", 10 * MIB, None)
        self.assertEqual(trim.report(savings, dry_run=True)[1:], [
            "compressed files         10.0 MiB -> ? MiB",
            "at least 3.0 MiB would be freed"])

    def test_a_folder_without_a_build_is_an_error(self):
        shutil.rmtree(self.debug)
        with self.assertRaisesRegex(project.CargoError, "There is no cargo build in %s/target" % self.root):
            self.trim()


del WithBuild  # else unittest runs it too

if __name__ == "__main__":
    unittest.main()
