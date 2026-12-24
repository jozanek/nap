"""`fix_hashes` on a made-up build folder (no Swift needed)."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from nap import argshash, cli, flags, manifest, restore, swift
from nap.options import Table

from .util import copy, git, read, warnings_in, write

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


def module_command(root, module, package, sources, extra=()):
    """The manifest text of a module compile in ROOT, and its arguments."""
    build = os.path.join(root, ".build", "debug", module + ".build")
    os.makedirs(build)
    args = [
        "-module-name", module,
        "-output-file-map", build + "/output-file-map.json",
        "-incremental", "-c", "@" + build + "/sources",
        "-I", root + "/.build/debug/Modules",
        "-package-name", package,
        "-enable-incremental-file-hashing",
    ] + list(extra)
    text = '  "C.%s":\n    tool: shell\n    inputs: %s\n    args: %s\n' % (
        module, json.dumps(sources), json.dumps([SWIFTC] + args))
    return text, args


def make_root(base, name, extra=(), structure=True, folders=()):
    """A root with the module `M` in the target folder `Sources/M`. Without STRUCTURE, no `PackageStructure`.

    FOLDERS are more folders that `PackageStructure` lists.
    """
    root = os.path.join(base, name)
    # One source in the target folder is enough. The other one is generated, like `resource_bundle_accessor.swift`.
    text, args = module_command(root, "M", PACKAGE_NAMES[name],
                                [root + "/Sources/M/M.swift", root + "/.build/debug/M.build/derived.swift"], extra)
    if structure:
        inputs = [root + "/Sources/M/"] + list(folders) + [root + "/Package.swift"]
        text = '  "PackageStructure":\n    tool: package-structure-tool\n    inputs: %s\n' % json.dumps(inputs) + text
    write(os.path.join(root, ".build", "debug.yaml"), "commands:\n" + text, "w")
    return root, args


def add_module(root, module, package, sources):
    """Add a module compile to the manifest of ROOT. Return its arguments."""
    text, args = module_command(root, module, package, sources)
    write(os.path.join(root, ".build", "debug.yaml"), text, "a")
    return args


def priors_of(root, module="M"):
    return os.path.join(root, ".build", "debug", module + ".build", "primary.priors")


def write_priors(root, args, module="M"):
    """A build record: some bytes, a file hash, and the arguments hash."""
    h = argshash.compute_hash(TABLE, args, argshash.swift_driver_path(SWIFTC))
    write(priors_of(root, module), b"DDEP\x00" + b"f" * 64 + b"\x01" + h.encode() + b"\x02tail")
    return h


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

    def test_missing_record(self):
        old, _ = make_root(self.base, "wt-a")
        new, _ = make_root(self.base, "wt-b")
        self.assertEqual(restore.fix_hashes(old, new, TABLE), [("M", "no build record")])


class WithRoots(unittest.TestCase):
    """OLD with a made-up build, and an empty NEW. `cp` runs; the plan step (`swift`) never runs."""

    def setUp(self):
        base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        self.old, _ = make_root(base, "wt-a")
        self.new = os.path.join(base, "wt-b")
        os.makedirs(self.new)
        self.commands = []

    def fake_run(self, fail):
        """A `subprocess.run` that adds every command to `self.commands` and fails the one that FAIL names."""
        real_run = subprocess.run

        def run(argv, **kwargs):
            self.commands.append(argv)
            if argv[0] == fail:
                if fail == "cp":
                    os.makedirs(argv[-1])  # cp stopped in the middle
                raise subprocess.CalledProcessError(1, argv)
            return real_run(argv, **kwargs)
        return run

    def restore(self, fail="swift", raw_flags=("-Xswiftc", "-DX"), **kwargs):
        """Run `restore`. The command that FAIL names (`cp` or `swift`) fails."""
        kwargs.setdefault("log", lambda *_: None)
        with mock.patch.object(restore.subprocess, "run", side_effect=self.fake_run(fail)):
            return restore.restore(self.old, self.new, list(raw_flags) if raw_flags else None,
                                   hashing=False, **kwargs)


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
        with self.assertRaisesRegex(restore.RestoreError, r"copying .* failed \(exit code 1\)"):
            self.restore(fail="cp")
        self.assertEqual(os.listdir(self.new), [])

    def test_a_failed_plan_says_why_and_removes_the_clone(self):
        with self.assertRaisesRegex(restore.RestoreError, r"planning the build .* failed \(exit code 1\)"):
            self.restore(fail="swift")
        self.assertEqual(os.listdir(self.new), [])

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
        with self.assertRaises(restore.RestoreError):
            self.restore(fail="cp")
        with self.assertRaisesRegex(restore.RestoreError, "planning the build"):
            self.restore(fail="swift")  # the second run got as far as the plan: no ".build exists already"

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
        with self.assertRaisesRegex(restore.RestoreError, r"planning the build .* failed \(exit code 1\)"):
            self.restore(fail="swift", log=lines.append)  # the first error is the one we raise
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
        with mock.patch.object(restore, "_run", side_effect=restore.RestoreError("boom")):
            with self.assertRaisesRegex(restore.RestoreError, "boom"):
                self.restore(log=lines.append)
        self.assertEqual(warnings_in(lines), [])

    def test_a_build_folder_in_new_stays_when_the_restore_is_refused(self):
        build = os.path.join(self.new, ".build")
        os.makedirs(build)
        write(os.path.join(build, "keep.txt"), "mine", "w")
        with self.assertRaisesRegex(restore.RestoreError, "exists already"):
            self.restore()
        self.assertEqual(os.listdir(build), ["keep.txt"])

    def test_the_command_line_shows_the_error_and_no_traceback(self):
        err = io.StringIO()
        with mock.patch.object(swift, "supports_hashing", return_value=False), \
                mock.patch.object(restore.subprocess, "run", side_effect=self.fake_run("swift")):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                code = cli.main(["restore", self.old, self.new, "--", "-Xswiftc", "-DX"])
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
                mock.patch.object(restore, "_remove"):  # a kill: no cleanup runs
            with self.assertRaises(restore.RestoreError):
                self.restore(fail="swift")
        self.assertEqual(states, [False])
        build = os.path.join(self.new, ".build")
        self.assertEqual(read(os.path.join(build, "f.d")), os.fsencode(self.new) + b"/a.swift")
        self.assertEqual(flags.load(self.new).flags, ["-Xswiftc", "-DX"])  # the given flags, before the plan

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


class RestoreUsesTheRule(WithRoots):
    """`restore` plans with the settings from `flags.decide`. `Decide` in `test_flags.py` tests the rule itself."""

    def plan(self, build_tests=None):
        """The plan command of a restore from OLD, whose build has the test targets."""
        flags.save(self.old, flags.Settings(True, ["-Xswiftc", "-DX"]))
        # Without the clone and the relocation, the plan step runs on every system.
        with mock.patch.object(restore, "_run") as run, mock.patch.object(restore.relocate, "relocate") as relocate:
            relocate.return_value = {"patched": 0, "files": 0}
            with self.assertRaises(manifest.NoManifest):  # nothing wrote a manifest in NEW
                restore.restore(self.old, self.new, build_tests=build_tests, hashing=False, log=lambda *_: None)
        return run.call_args_list[-1].args[0]

    def test_the_plan_uses_the_saved_settings(self):
        self.assertEqual(self.plan(), ["swift", "build", "--package-path", self.new, "--build-tests",
                                       "--print-manifest-job-graph", "-Xswiftc", "-DX"])

    def test_an_explicit_no_tests_wins_over_the_saved_choice(self):
        self.assertNotIn("--build-tests", self.plan(build_tests=False))


class ForcedRestore(WithRoots):
    """`test_donor.py` tests what --force skips."""

    def test_force_goes_on_with_a_warning(self):
        flags.save(self.old, flags.Settings(True, ["-c", "release"]))
        write(manifest.manifest_path(self.old, "release"), "commands:\n", "w")
        lines = []
        with self.assertRaisesRegex(restore.RestoreError, "copying"):
            self.restore(fail="cp", raw_flags=None, force=True, log=lines.append)
        self.assertEqual(len(warnings_in(lines)), 1, lines)
        self.assertIn("%s has no Swift module" % self.old, lines[0])


if __name__ == "__main__":
    unittest.main()
