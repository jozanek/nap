"""`fix_hashes` and `restore` on a made-up build folder (no Swift needed)."""
import contextlib
import io
import os
import shutil
import tempfile
import unittest
from unittest import mock

from nap import cli
from nap.swift import doctor, flags, manifest, restore
from nap.swift.flags import HASHING, Settings
from nap.swift.toolchain import ToolchainError

from .fake_toolchain import FakeToolchain
from .util import (TABLE, add_module, arguments_hash, copy, git, make_root, priors_of, read, warnings_in, write,
                   write_priors)

DX = ["-Xswiftc", "-DX"]


class FixHashes(unittest.TestCase):
    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp())

    def clone_record(self, old, new, module="M"):
        """What `restore` does: NEW gets a copy of OLD's build record."""
        copy(priors_of(old, module), priors_of(new, module))

    def test_same_command_line_in_a_new_folder_is_patched(self):
        old, old_args = make_root(self.base, "wt-a")
        new, new_args = make_root(self.base, "wt-b")
        old_hash = write_priors(old, old_args)
        self.clone_record(old, new)
        self.assertEqual(restore.fix_hashes(old, new, TABLE), [("M", "patched")])
        new_hash = arguments_hash(new_args)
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

    def test_a_dependency_keeps_its_package_name(self):
        # A git dependency in edit mode, and a path dependency in NEW: another identity, the same source path (#33).
        # The first case is the control: a dependency with the same identity is patched.
        for new_package, status in (("lib_one", "patched"), ("lib_two", "command line changed")):
            with self.subTest(new_package=new_package):
                base = os.path.realpath(tempfile.mkdtemp())
                sources = [os.path.join(base, "lib-two", "Sources", "D", "D.swift")]
                old, old_args = make_root(base, "wt-a")
                new, _ = make_root(base, "wt-b")
                old_dependency = add_module(old, "D", "lib_one", sources)
                add_module(new, "D", new_package, sources)
                write_priors(old, old_args)
                write_priors(old, old_dependency, "D")
                self.clone_record(old, new)
                self.clone_record(old, new, "D")
                self.assertEqual(restore.fix_hashes(old, new, TABLE), [("M", "patched"), ("D", status)])

    def test_a_dependency_with_a_prebuild_plugin_keeps_its_package_name(self):
        # `PackageStructure` also lists the output folder of a prebuild plugin of a dependency. The generated source of
        # `G` must not make `G` a root module. Else, the name is moved in `D` too, which has no generated source.
        library = os.path.join(self.base, "lib-two", "Sources")
        output = os.path.join(self.base, "wt-b", ".build", "plugins", "outputs", "lib-two", "G", "out") + "/"
        old, old_args = make_root(self.base, "wt-a")
        new, _ = make_root(self.base, "wt-b", folders=[output])
        old_dependency = add_module(old, "D", "lib_one", [library + "/D/D.swift"])
        add_module(new, "D", "lib_two", [library + "/D/D.swift"])
        add_module(new, "G", "lib_two", [library + "/G/G.swift", output + "Generated.swift"])
        write_priors(old, old_args)
        write_priors(old, old_dependency, "D")
        self.clone_record(old, new)
        self.clone_record(old, new, "D")
        self.assertEqual(restore.fix_hashes(old, new, TABLE),
                         [("M", "patched"), ("D", "command line changed"), ("G", "no build record")])

    def test_a_module_with_the_name_of_the_root_package_and_no_source_in_a_target_folder_is_patched(self):
        # The runner of the tests has only a generated source. It still has the name of the root package.
        old, old_args = make_root(self.base, "wt-a")
        new, _ = make_root(self.base, "wt-b")
        old_runner = add_module(old, "R", "wt_a", [old + "/.build/debug/R.build/runner.swift"])
        add_module(new, "R", "wt_b", [new + "/.build/debug/R.build/runner.swift"])
        write_priors(old, old_args)
        write_priors(old, old_runner, "R")
        self.clone_record(old, new)
        self.clone_record(old, new, "R")
        self.assertEqual(restore.fix_hashes(old, new, TABLE), [("M", "patched"), ("R", "patched")])

    def test_without_package_structure_no_name_is_moved(self):
        # We cannot tell the modules of the root package. The safe answer: the module is built again.
        old, old_args = make_root(self.base, "wt-a")
        new, _ = make_root(self.base, "wt-b", structure=False)
        write_priors(old, old_args)
        self.clone_record(old, new)
        self.assertEqual(restore.fix_hashes(old, new, TABLE), [("M", "command line changed")])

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

    def test_an_unknown_option_only_in_the_moved_command_line_is_reported(self):
        # The moved command line reads the response file of OLD. The record already holds the hash of NEW.
        old, _ = make_root(self.base, "wt-a")
        new, new_args = make_root(self.base, "wt-b")
        write(os.path.join(old, ".build", "debug", "M.build", "sources"), "-no-such-option-xyz", "w")
        write(os.path.join(new, ".build", "debug", "M.build", "sources"), "-DX", "w")
        write_priors(new, new_args)
        self.assertEqual(restore.fix_hashes(old, new, TABLE), [("M", "unknown option")])

    def test_without_a_manifest_in_old_no_name_is_moved(self):
        old, old_args = make_root(self.base, "wt-a")
        new, _ = make_root(self.base, "wt-b")
        write_priors(old, old_args)
        self.clone_record(old, new)
        os.unlink(os.path.join(old, ".build", "debug.yaml"))
        self.assertEqual(restore.fix_hashes(old, new, TABLE), [("M", "command line changed")])

    def test_a_patched_record_keeps_its_file_time(self):
        old, old_args = make_root(self.base, "wt-a")
        new, _ = make_root(self.base, "wt-b")
        write_priors(old, old_args)
        self.clone_record(old, new)
        os.utime(priors_of(new), ns=(1_000_000_000, 1_000_000_000))
        self.assertEqual(restore.fix_hashes(old, new, TABLE), [("M", "patched")])
        self.assertEqual(os.stat(priors_of(new)).st_mtime_ns, 1_000_000_000)

    def test_missing_record(self):
        old, _ = make_root(self.base, "wt-a")
        new, _ = make_root(self.base, "wt-b")
        self.assertEqual(restore.fix_hashes(old, new, TABLE), [("M", "no build record")])


class WithRoots(unittest.TestCase):
    """OLD with a build of the fake toolchain and no saved flags, as after a plain `swift build`. NEW is empty."""

    BUILT = Settings(True, DX + HASHING)

    def setUp(self):
        base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        self.old, self.new = os.path.join(base, "wt-a"), os.path.join(base, "wt-b")
        os.makedirs(self.new)
        FakeToolchain().build(self.old, self.BUILT)

    def restore(self, raw_flags=DX, hashing=True, fail=None, **kwargs):
        """Run `restore` with a fake toolchain, `self.toolchain`. Its operation FAIL fails."""
        kwargs.setdefault("log", lambda *_: None)
        self.toolchain = FakeToolchain(hashing, fail)
        return restore.restore(self.toolchain, self.old, self.new, raw_flags, **kwargs)


class WholeRestore(WithRoots):
    """A `restore` from its first step to its last one. `Decide` in `test_flags.py` tests the rule for the settings."""

    def test_with_the_saved_flags_of_the_donor(self):
        flags.save(self.old, self.BUILT)
        self.assertEqual(self.restore(raw_flags=None), [("M", "patched")])
        self.assertEqual(self.toolchain.calls[-1], ("plan", self.new, self.BUILT))
        self.assertEqual(flags.load(self.new), self.BUILT)
        self.assertEqual(doctor.doctor(self.new), [("M", "match")])
        self.assertEqual(doctor.doctor(self.old), [("M", "match")])  # the donor is as it was
        self.assertEqual(os.listdir(self.new), [".build"])

    def test_given_flags_that_are_right_are_saved_in_the_donor(self):
        self.assertEqual(self.restore(raw_flags=DX), [("M", "patched")])
        self.assertEqual(flags.load(self.old), self.BUILT)
        self.assertEqual(flags.load(self.new), self.BUILT)

    def test_given_flags_that_are_wrong_are_not_saved_in_the_donor(self):
        self.assertEqual(self.restore(raw_flags=["-Xswiftc", "-DY"]), [("M", "command line changed")])
        self.assertIsNone(flags.load(self.old))
        self.assertEqual(doctor.doctor(self.new), [("M", "no match")])  # so the driver compiles the module in full

    def test_given_flags_do_not_replace_the_saved_flags_of_the_donor(self):
        saved = Settings(False, DX + HASHING)
        flags.save(self.old, saved)
        self.assertEqual(self.restore(raw_flags=DX), [("M", "patched")])
        self.assertEqual(flags.load(self.old), saved)
        self.assertEqual(flags.load(self.new), self.BUILT)

    def test_an_explicit_no_tests_wins_over_the_saved_choice(self):
        flags.save(self.old, self.BUILT)
        self.restore(raw_flags=None, build_tests=False)
        self.assertEqual(self.toolchain.calls[-1], ("plan", self.new, Settings(False, DX + HASHING)))
        self.assertEqual(flags.load(self.new), Settings(False, DX + HASHING))

    def test_the_file_times_are_copied_only_without_file_hashing(self):
        for hashing, expected in ((False, 10**18), (True, 2 * 10**18)):
            with self.subTest(hashing=hashing):
                self.setUp()
                built = Settings(True, DX + (HASHING if hashing else []))  # the flag is a part of the arguments hash
                FakeToolchain(hashing).build(self.old, built)
                for root, time in ((self.old, 10**18), (self.new, 2 * 10**18)):
                    write(os.path.join(root, "same.swift"), b"x")
                    os.utime(os.path.join(root, "same.swift"), ns=(time, time))
                self.assertEqual(self.restore(hashing=hashing), [("M", "patched")])
                self.assertEqual(os.stat(os.path.join(self.new, "same.swift")).st_mtime_ns, expected)
                self.assertEqual(flags.load(self.new), built)


SKIP_AS_ROOT = unittest.skipIf(os.geteuid() == 0, "root can remove the files of a read-only folder")


def files_under(folder):
    """The paths of all files under FOLDER, relative to it, sorted."""
    return sorted(
        os.path.relpath(os.path.join(dirpath, name), folder)
        for dirpath, _dirs, names in os.walk(folder)
        for name in names
    )


class RestoreErrors(WithRoots):
    """A failed step ends in an error that says why, and leaves nothing in NEW."""

    def test_a_failed_copy_leaves_no_partial_folder(self):
        with self.assertRaisesRegex(ToolchainError, r"copying .* failed \(exit code 1\)"):
            self.restore(fail="clone")
        self.assertEqual(os.listdir(self.new), [])

    def test_a_failed_plan_says_why_and_removes_the_clone(self):
        with self.assertRaisesRegex(ToolchainError, r"planning the build .* failed \(exit code 1\)"):
            self.restore(fail="plan")
        self.assertEqual(os.listdir(self.new), [])
        self.assertIsNone(flags.load(self.old))  # nothing proved the given flags

    def test_a_system_error_in_a_step_removes_the_clone(self):
        error = PermissionError(13, "Permission denied", "/x/file.o")
        with mock.patch.object(restore.relocate, "relocate", side_effect=error):
            with self.assertRaises(PermissionError):
                self.restore()
        self.assertEqual(os.listdir(self.new), [])

    def restore_with_a_late_build(self, make_build):
        """Run a restore where MAKE_BUILD makes NEW/.build after the checks, as in a race. The restore must stop."""
        real_relocate = restore.relocate.relocate

        def build_first(*args):
            make_build(os.path.join(self.new, ".build"))
            return real_relocate(*args)

        with mock.patch.object(restore.relocate, "relocate", side_effect=build_first):
            with self.assertRaises(OSError):  # the command line shows it as an error, without a traceback
                self.restore()
        self.assertEqual(os.listdir(self.new), [".build"])  # it is not ours, so it stays

    def test_a_symlink_that_appears_after_the_checks_stays_and_nothing_is_written_behind_it(self):
        target = os.path.join(os.path.dirname(self.new), "elsewhere")
        os.makedirs(target)
        self.restore_with_a_late_build(lambda build: os.symlink(target, build))
        self.assertTrue(os.path.islink(os.path.join(self.new, ".build")))
        self.assertEqual(os.listdir(target), [])

    def test_a_build_that_appears_after_the_checks_stays_as_it_is(self):
        def make_build(build):
            os.makedirs(build)
            write(os.path.join(build, "keep.txt"), "mine", "w")
        self.restore_with_a_late_build(make_build)
        self.assertEqual(os.listdir(os.path.join(self.new, ".build")), ["keep.txt"])

    def test_a_retry_after_a_failed_copy_is_possible(self):
        with self.assertRaises(ToolchainError):
            self.restore(fail="clone")
        self.assertEqual(self.restore(), [("M", "patched")])

    def make_one_folder_that_stays(self):
        """Add a read-only folder with a file, and 30 folders with a file, to OLD's build.

        `cp -p` copies the mode, so `rmtree` can not remove the file in the clone of the read-only folder.
        The other 30 files show that the cleanup goes on after that error.
        """
        build = os.path.join(self.old, ".build")
        for i in range(30):
            os.makedirs(os.path.join(build, "n%02d" % i))
            write(os.path.join(build, "n%02d" % i, "file"), "x", "w")
        folder = os.path.join(build, "read-only")
        os.makedirs(folder)
        write(os.path.join(folder, "file"), "x", "w")
        os.chmod(folder, 0o500)

        def make_writable():
            for root in (self.old, self.new):
                for path, _dirs, _names in os.walk(root):
                    if os.path.basename(path) == "read-only":
                        os.chmod(path, 0o700)
        self.addCleanup(make_writable)

    @SKIP_AS_ROOT
    def test_a_clone_that_can_not_be_removed_stays_and_the_warning_says_so(self):
        self.make_one_folder_that_stays()
        clone = os.path.join(self.new, ".build")
        lines = []
        with self.assertRaisesRegex(ToolchainError, r"planning the build .* failed \(exit code 1\)"):
            self.restore(fail="plan", log=lines.append)  # the first error is the one we raise
        self.assertEqual(files_under(clone), [os.path.join("read-only", "file")])  # all else is removed
        warnings = warnings_in(lines)
        self.assertEqual(len(warnings), 1, lines)
        self.assertIn("could not remove " + clone, warnings[0])
        self.assertIn("Permission denied", warnings[0])

    @SKIP_AS_ROOT
    def test_a_failed_cleanup_is_reported_after_a_stop_with_ctrl_c_too(self):
        self.make_one_folder_that_stays()
        lines = []
        with mock.patch.object(restore.relocate, "relocate", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.restore(log=lines.append)
        self.assertEqual(len(warnings_in(lines)), 1, lines)
        private, = os.listdir(self.new)
        self.assertIn("could not remove " + os.path.join(self.new, private), warnings_in(lines)[0])

    def test_a_clone_that_never_existed_is_no_problem(self):
        lines = []
        with mock.patch.object(FakeToolchain, "clone", side_effect=FileNotFoundError(2, "No such file", "cp")):
            with self.assertRaises(FileNotFoundError):
                self.restore(log=lines.append)
        self.assertEqual(warnings_in(lines), [])
        self.assertEqual(os.listdir(self.new), [])

    def test_a_build_folder_in_new_stays_when_the_restore_is_refused(self):
        build = os.path.join(self.new, ".build")
        os.makedirs(build)
        write(os.path.join(build, "keep.txt"), "mine", "w")
        with self.assertRaisesRegex(restore.RestoreError, "exists already"):
            self.restore()
        self.assertEqual(os.listdir(build), ["keep.txt"])

    def test_the_command_line_shows_the_error_and_no_traceback(self):
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = cli.main(["restore", self.old, self.new, "--"] + DX, FakeToolchain(fail="plan"))
        self.assertEqual(code, 2)
        self.assertRegex(err.getvalue(), r"^error: planning the build .* failed \(exit code 1\)\n$")


class CloneInAPrivateFolder(WithRoots):
    """`.build` appears only when the clone is ready. `test_integration.py` kills a real restore."""

    def test_the_clone_is_ready_when_build_appears(self):
        write(os.path.join(self.old, ".build", "f.d"), os.fsencode(self.old) + b"/a.swift")
        states = []

        def look(*_):
            states.append(os.path.exists(os.path.join(self.new, ".build")))
        real_relocate = restore.relocate.relocate
        with mock.patch.object(restore.relocate, "relocate", side_effect=lambda *a: look() or real_relocate(*a)), \
                mock.patch.object(restore, "remove"):  # a kill: no cleanup of `.build` runs
            with self.assertRaises(ToolchainError):
                self.restore(fail="plan")
        self.assertEqual(states, [False])
        build = os.path.join(self.new, ".build")
        self.assertEqual(read(os.path.join(build, "f.d")), os.fsencode(self.new) + b"/a.swift")
        self.assertEqual(flags.load(self.new), self.BUILT)  # from the given flags, before the plan

    def test_git_does_not_show_the_private_folder(self):
        git(self.new, "init", "-q")
        shown = []

        def look(*_):
            self.assertEqual(len([n for n in os.listdir(self.new) if n.startswith(".build-nap-")]), 1)
            shown.append(git(self.new, "status", "--porcelain"))
            raise KeyboardInterrupt
        with mock.patch.object(restore.relocate, "relocate", side_effect=look):
            with self.assertRaises(KeyboardInterrupt):
                self.restore()
        self.assertEqual(shown, [""])


class ForcedRestore(WithRoots):
    """`test_donor.py` tests what --force skips."""

    def test_force_goes_on_with_a_warning(self):
        flags.save(self.old, Settings(True, ["-c", "release"]))
        write(manifest.manifest_path(self.old, "release"), "commands:\n", "w")
        lines = []
        with self.assertRaisesRegex(ToolchainError, "copying"):
            self.restore(fail="clone", raw_flags=None, force=True, log=lines.append)
        self.assertEqual(len(warnings_in(lines)), 1, lines)
        self.assertIn("%s has no Swift module" % self.old, lines[0])


if __name__ == "__main__":
    unittest.main()
