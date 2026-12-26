import contextlib
import io
import os
import shutil
import tempfile
import unittest

from unittest import mock

from nap import cli, status as status_mod, worktree
from nap.cargo import build as cargo_build, idle as cargo_idle, restore as cargo_restore, trim as cargo_trim
from nap.restore import RestoreError
from nap.swift import build as swift_build, flags, manifest, restore as swift_restore
from nap.swift.toolchain import Toolchain, ToolchainError

from .fake_toolchain import FakeToolchain
from .util import put, write

TOOLCHAIN = FakeToolchain()


def run_cli(*argv, toolchain=TOOLCHAIN):
    """Run `nap ARGV`. Return the exit code, stdout and stderr."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv), toolchain)
    return code, out.getvalue(), err.getvalue()


class GivesTheToolchain(unittest.TestCase):
    """Each command that needs a toolchain gets the one of `main`, as the first argument."""

    COMMANDS = (
        (["build", "a"], swift_build, "build", mock.Mock(returncode=0)),
        (["test", "a"], swift_build, "test", mock.Mock(returncode=0)),
        (["restore", "a", "b"], swift_restore, "restore", []),
        (["refresh", "a"], worktree, "refresh", 0),
        (["new", "a", "br"], worktree, "new_worktree", "/p"),
        (["status", "a", "b"], status_mod, "status", []),
    )

    def test_a_given_toolchain(self):
        for argv, module, name, result in self.COMMANDS:
            with self.subTest(argv=argv), mock.patch.object(module, name, return_value=result) as fake:
                self.assertEqual(run_cli(*argv)[0], 0)
                self.assertIs(fake.call_args.args[0], TOOLCHAIN)

    def test_the_real_one_is_the_default(self):
        with mock.patch.object(swift_build, "build", return_value=mock.Mock(returncode=0)) as fake:
            self.assertEqual(run_cli("build", "a", toolchain=None)[0], 0)
        self.assertIsInstance(fake.call_args.args[0], Toolchain)


class Options(unittest.TestCase):
    """Options work before and after the folders. Everything after `--` is for swift."""

    def restore_call(self, *argv):
        with mock.patch.object(swift_restore, "restore", return_value=[]) as fake:
            code, _, _ = run_cli(*argv)
        self.assertEqual(code, 0)
        return fake.call_args

    def test_restore_options_work_after_the_folders(self):
        for argv in (
            ["restore", "--force", "--no-tests", "a", "b"],
            ["restore", "a", "b", "--force", "--no-tests"],
        ):
            with self.subTest(argv=argv):
                call = self.restore_call(*argv)
                self.assertEqual(call.args, (TOOLCHAIN, "a", "b", None))
                self.assertEqual(
                    call.kwargs,
                    {"build_tests": False, "force": True, "log": cli._log},
                )

    def test_restore_flags_after_the_dashes_stay_flags(self):
        call = self.restore_call("restore", "a", "b", "--force", "--", "-Xswiftc", "-DX", "--no-tests")
        self.assertEqual(call.args, (TOOLCHAIN, "a", "b", ["-Xswiftc", "-DX", "--no-tests"]))
        self.assertTrue(call.kwargs["force"])
        self.assertIsNone(call.kwargs["build_tests"])  # `--no-tests` came after `--`: it is a swift flag

    def build_call(self, *argv):
        with mock.patch.object(swift_build, "build", return_value=mock.Mock(returncode=0)) as fake:
            code, _, _ = run_cli(*argv)
        self.assertEqual(code, 0)
        return fake.call_args

    def test_build_no_tests_works_after_the_folder(self):
        call = self.build_call("build", "a", "--no-tests")
        self.assertEqual(call.args, (TOOLCHAIN, "a", None))
        self.assertFalse(call.kwargs["build_tests"])

    def test_build_flags_after_the_dashes(self):
        call = self.build_call("build", "a", "--no-tests", "--", "-Xswiftc", "-DX")
        self.assertEqual(call.args, (TOOLCHAIN, "a", ["-Xswiftc", "-DX"]))
        self.assertFalse(call.kwargs["build_tests"])

    def test_a_failed_build_says_that_the_flags_were_not_saved(self):
        with mock.patch.object(swift_build, "build", return_value=mock.Mock(returncode=1)):
            code, _, err = run_cli("build", "a", "--", "-Xswiftc", "-DX")
        self.assertEqual(code, 1)
        self.assertIn("not saved", err)

    def test_test_arguments_after_the_dashes(self):
        with mock.patch.object(swift_build, "test", return_value=mock.Mock(returncode=0)) as fake:
            code, _, _ = run_cli("test", "a", "--", "--filter", "X")
        self.assertEqual(code, 0)
        self.assertEqual(fake.call_args.args, (TOOLCHAIN, "a", ["--filter", "X"]))

    def test_a_command_without_flags_refuses_the_dashes(self):
        with self.assertRaises(SystemExit) as cm:
            run_cli("status", "a", "b", "--", "-DX")
        self.assertEqual(cm.exception.code, 2)


class CargoProject(unittest.TestCase):
    """The same commands work for a cargo project. The cargo part does the work, and Swift is never asked."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        put(os.path.join(self.root, "Cargo.toml"))

    def test_what_is_only_for_swift_is_refused(self):
        for argv, error in (
            (["test", self.root], "`nap test` is for Swift packages. Run `cargo test` in %s." % self.root),
            (["doctor", self.root], "`nap doctor` is for Swift packages."),
            (["build", self.root, "--no-tests"], "`--no-tests` does nothing for a cargo project."),
            (["restore", self.root, "b", "--no-tests"], "`--no-tests` does nothing for a cargo project."),
            (["restore", self.root, "b", "--", "-DX"], "a flag after `--` does nothing for a cargo project."),
            (["trim", self.root, "--configuration", "debug"], "`--configuration` does nothing for a cargo project."),
        ):
            with self.subTest(argv[0]):
                self.assertEqual(run_cli(*argv), (2, "", "error: %s\n" % error))

    def test_what_is_only_for_cargo_is_refused(self):
        os.remove(os.path.join(self.root, "Cargo.toml"))
        code, _, err = run_cli("trim", self.root, "--keep-incremental")
        self.assertEqual((code, err), (2, "error: `--keep-incremental` does nothing for a Swift package.\n"))
        self.assertEqual(run_cli("trim-idle", self.root), (2, "", "error: `nap trim-idle` is for cargo projects.\n"))

    def test_build_gives_the_command_to_cargo(self):
        for argv, command in ((["--", "test", "--no-run"], ["test", "--no-run"]), ([], [])):
            with mock.patch.object(cargo_build, "build", return_value=0) as fake:
                self.assertEqual(run_cli("build", self.root, *argv)[0], 0)
            fake.assert_called_once_with(self.root, command, log=cli._log)

    def test_restore_and_new_name_the_commands_of_the_donor(self):
        # Only the same features and the same profile use the build of the donor again.
        put(os.path.join(self.root, "target", "nap.json"),
            '{"commands": [["test", "--no-run"], ["clippy", "--features", "a b"]], "wrapper": true}')
        advice = ("Now run cargo in %s.\nThe donor has the build of these commands:\n"
                  "  cargo test --no-run\n  cargo clippy --features 'a b'\n" % self.root)
        with mock.patch.object(cargo_restore, "restore") as fake:
            self.assertEqual(run_cli("restore", self.root, self.root, "--force"), (0, advice, ""))
        fake.assert_called_once_with(self.root, self.root, force=True, log=cli._log)
        with mock.patch.object(worktree, "new_worktree", return_value=self.root):
            self.assertEqual(run_cli("new", self.root, "br"), (0, "Created worktree: %s\n%s" % (self.root, advice), ""))

    def test_trim_shows_the_savings(self):
        savings = [cargo_trim.Saving("compressed files", 3 * 2**20, 2**20)]
        with mock.patch.object(cargo_trim, "trim", return_value=savings) as fake:
            code, out, _ = run_cli("trim", self.root, "--keep-incremental", "--dry-run")
        self.assertEqual((code, out.splitlines()), (0, cargo_trim.report(savings, dry_run=True)))
        fake.assert_called_once_with(self.root, keep_incremental=True, dry_run=True, log=cli._log)

    def trim_idle(self, *argv, results=()):
        with mock.patch.object(cargo_idle, "trim_idle", return_value=results) as fake, \
                mock.patch.object(os, "nice") as nice:  # it would slow down the other tests
            result = run_cli("trim-idle", self.root, *argv)
        nice.assert_called_once_with(10)
        return result, fake.call_args

    def test_trim_idle_shows_a_line_for_each_worktree(self):
        good = [cargo_idle.Result("/w/a", "2.0 MiB freed", 2 * 2**20), cargo_idle.Result("/w/b", "skipped, x")]
        self.assertEqual(self.trim_idle(results=good)[0],
                         (0, "/w/a: 2.0 MiB freed\n/w/b: skipped, x\n2.0 MiB freed\n", ""))
        # A program that starts this command regularly must see the failure.
        bad = [cargo_idle.Result("/w/c", "the trim failed: x", failed=True)] + good
        code, out, err = self.trim_idle("--dry-run", results=bad)[0]
        self.assertEqual((code, err), (1, "warning: /w/c: the trim failed: x\n"))
        self.assertTrue(out.endswith("at least 2.0 MiB would be freed\n"))

    def test_trim_idle_gets_the_times_in_seconds(self):
        for argv, idle, full_after, dry_run in (
            ([], 30 * 60, 24 * 3600, False),
            (["--idle", "5", "--full-after", "0.5", "--dry-run"], 5 * 60, 1800, True),
        ):
            with self.subTest(argv=argv):
                call = self.trim_idle(*argv)[1]
                self.assertEqual(call, mock.call(
                    self.root, idle=idle, full_after=full_after, dry_run=dry_run, log=cli._log))


class Errors(unittest.TestCase):
    """A known error is one line on stderr and exit code 2, never a traceback."""

    def test_a_known_error_is_one_line(self):
        for argv, module, name, error in (
            (["restore", "a", "b"], swift_restore, "restore", RestoreError("no good")),
            (["restore", "a", "b"], swift_restore, "restore", ToolchainError("planning", 1)),
            (["new", "a", "br"], worktree, "new_worktree", worktree.WorktreeError("no good")),
            (["new", "a", "br"], worktree, "new_worktree", ToolchainError("planning", 1)),
            (["refresh", "a"], worktree, "refresh", worktree.WorktreeError("no good")),
            (["test", "a"], swift_build, "test", swift_build.NoFlagsError("no good")),
        ):
            with self.subTest(argv=argv, error=error), mock.patch.object(module, name, side_effect=error):
                code, _, err = run_cli(*argv)
                self.assertEqual((code, err), (2, "error: %s\n" % error))

    def test_a_system_error_is_one_line(self):
        with mock.patch.object(swift_build, "build", side_effect=FileNotFoundError(2, "No such file or directory", "swift")):
            code, _, err = run_cli("build", "a")
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("error: "))
        self.assertEqual(err.count("\n"), 1)


class LogStreams(unittest.TestCase):
    """A warning goes to stderr, where the `error:` line goes. A line of progress stays on stdout (#32)."""

    @staticmethod
    def logging_fake(result):
        """A replacement for a function that takes `log`: it logs a line of progress and a warning."""
        def fake(*args, log, **kwargs):
            log("1. clone .build")
            log("warning: something stays on disk")
            return result
        return fake

    def test_a_warning_goes_to_stderr_and_a_line_of_progress_to_stdout(self):
        for argv, module, name, result in (
            (["restore", "a", "b"], swift_restore, "restore", []),
            (["new", "a", "br"], worktree, "new_worktree", "/p"),
            (["refresh", "a"], worktree, "refresh", 0),
        ):
            with self.subTest(argv=argv), mock.patch.object(module, name, side_effect=self.logging_fake(result)):
                code, out, err = run_cli(*argv)
                self.assertEqual(code, 0)
                self.assertIn("1. clone .build\n", out)
                self.assertNotIn("warning:", out)
                self.assertEqual(err, "warning: something stays on disk\n")

    def test_a_merged_capture_keeps_the_order(self):
        # Like `2>&1` into a pipe: both streams write to one place, and stdout is buffered.
        merged = io.BytesIO()
        out, err = io.TextIOWrapper(merged), io.TextIOWrapper(merged, line_buffering=True)
        lines = ["1. clone .build", "warning: something stays on disk", "2. replace the root path"]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            for line in lines:
                cli._log(line)
        self.assertEqual(merged.getvalue().decode().splitlines(), lines)

    def test_a_closed_pipe_does_not_stop_the_command(self):
        # With `nap new ... | head -1`, an error here would stop the rollback before it deletes the new branch.
        closed = mock.Mock(**{"write.side_effect": BrokenPipeError})
        with contextlib.redirect_stdout(closed), contextlib.redirect_stderr(closed):
            cli._log("1. clone .build")
            cli._log("warning: something stays on disk")
        self.assertEqual(closed.write.call_count, 2)


class NoBuild(unittest.TestCase):
    """Commands that read a build must say so when the folder has none."""

    def setUp(self):
        self.root = tempfile.mkdtemp()

    def test_read_commands_raises_a_clear_error(self):
        with self.assertRaises(manifest.NoManifest) as cm:
            manifest.read_commands(os.path.join(self.root, ".build", "debug.yaml"))
        self.assertTrue(cm.exception.path.endswith("debug.yaml"))

    def test_doctor_says_to_build_first(self):
        code, _, err = run_cli("doctor", self.root)
        self.assertEqual(code, 2)
        self.assertIn("does not exist", err)
        self.assertIn("nap build " + self.root, err)

    def test_trim_says_to_build_first(self):
        code, _, err = run_cli("trim", self.root)
        self.assertEqual(code, 2)
        self.assertIn("`nap build %s`" % self.root, err)

    def test_doctor_says_that_a_release_build_can_not_be_checked(self):
        flags.save(self.root, flags.Settings(True, ["-c", "release"]))
        write(manifest.manifest_path(self.root, "release"), "commands:\n", "w")
        code, out, err = run_cli("doctor", self.root)
        self.assertEqual(code, 2)
        self.assertIn("%s has no Swift module" % self.root, err)
        self.assertNotIn("do not match", out)

    def test_trim_uses_the_saved_configuration(self):
        flags.save(self.root, flags.Settings(True, ["-c", "release"]))
        code, _, err = run_cli("trim", self.root)
        self.assertEqual(code, 2)
        self.assertIn("release.yaml does not exist", err)
        self.assertIn("`nap build %s`" % self.root, err)
        self.assertNotIn("replaces the saved flags", err)

    def test_trim_of_a_debug_build_with_saved_release_flags_warns_about_the_saved_flags(self):
        flags.save(self.root, flags.Settings(True, ["-c", "release"]))
        code, _, err = run_cli("trim", self.root, "--configuration", "debug")
        self.assertEqual(code, 2)
        self.assertIn("debug.yaml does not exist", err)
        self.assertIn("`nap build %s -- -c debug`" % self.root, err)

    def test_trim_of_a_release_build_needs_the_release_flag(self):
        code, _, err = run_cli("trim", self.root, "--configuration", "release")
        self.assertEqual(code, 2)
        self.assertIn("release.yaml does not exist", err)
        self.assertIn("`nap build %s -- -c release`" % self.root, err)
        self.assertIn("replaces the saved flags", err)


if __name__ == "__main__":
    unittest.main()
