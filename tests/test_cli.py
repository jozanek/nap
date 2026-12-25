import contextlib
import io
import os
import tempfile
import unittest

from unittest import mock

from nap import cli, flags, manifest, restore as restore_mod, status as status_mod, swift, worktree
from nap.toolchain import Toolchain, ToolchainError

from .fake_toolchain import FakeToolchain
from .util import write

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
        (["build", "a"], swift, "build", mock.Mock(returncode=0)),
        (["test", "a"], swift, "test", mock.Mock(returncode=0)),
        (["restore", "a", "b"], restore_mod, "restore", []),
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
        for argv, module, name, result in self.COMMANDS:
            with self.subTest(argv=argv), mock.patch.object(module, name, return_value=result) as fake:
                self.assertEqual(run_cli(*argv, toolchain=None)[0], 0)
                self.assertIsInstance(fake.call_args.args[0], Toolchain)


class Options(unittest.TestCase):
    """Options work before and after the folders. Everything after `--` is for swift."""

    def restore_call(self, *argv):
        with mock.patch.object(restore_mod, "restore", return_value=[]) as fake:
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
        with mock.patch.object(swift, "build", return_value=mock.Mock(returncode=0)) as fake:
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
        with mock.patch.object(swift, "build", return_value=mock.Mock(returncode=1)):
            code, _, err = run_cli("build", "a", "--", "-Xswiftc", "-DX")
        self.assertEqual(code, 1)
        self.assertIn("not saved", err)

    def test_test_arguments_after_the_dashes(self):
        with mock.patch.object(swift, "test", return_value=mock.Mock(returncode=0)) as fake:
            code, _, _ = run_cli("test", "a", "--", "--filter", "X")
        self.assertEqual(code, 0)
        self.assertEqual(fake.call_args.args, (TOOLCHAIN, "a", ["--filter", "X"]))

    def test_a_command_without_flags_refuses_the_dashes(self):
        with self.assertRaises(SystemExit) as cm:
            run_cli("status", "a", "b", "--", "-DX")
        self.assertEqual(cm.exception.code, 2)


class Errors(unittest.TestCase):
    """A known error is one line on stderr and exit code 2, never a traceback."""

    def test_a_known_error_is_one_line(self):
        for argv, module, name, error in (
            (["restore", "a", "b"], restore_mod, "restore", restore_mod.RestoreError("no good")),
            (["restore", "a", "b"], restore_mod, "restore", ToolchainError("planning", 1)),
            (["new", "a", "br"], worktree, "new_worktree", worktree.WorktreeError("no good")),
            (["new", "a", "br"], worktree, "new_worktree", ToolchainError("planning", 1)),
            (["refresh", "a"], worktree, "refresh", worktree.WorktreeError("no good")),
            (["test", "a"], swift, "test", swift.NoFlagsError("no good")),
        ):
            with self.subTest(argv=argv, error=error), mock.patch.object(module, name, side_effect=error):
                code, _, err = run_cli(*argv)
                self.assertEqual((code, err), (2, "error: %s\n" % error))

    def test_a_system_error_is_one_line(self):
        with mock.patch.object(swift, "build", side_effect=FileNotFoundError(2, "No such file or directory", "swift")):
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
            (["restore", "a", "b"], restore_mod, "restore", []),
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
