"""What nap needs from the Mac for a Swift package: the Swift toolchain, and the clone of a folder.

The functions that need it get a `Toolchain` as a parameter. The fast tests give
them another one, `tests/fake_toolchain.py`, so they need no Swift and no macOS.

`git` is not here. It runs on every machine, so the tests use the real one. The
cargo part (`nap/cargo/`) does not use this file. It starts cargo and clones files itself.
"""
import os
import subprocess
import tempfile

from .flags import HASHING_FLAG


def build_command(root, settings):
    build_tests = ["--build-tests"] if settings.build_tests else []
    return ["swift", "build", "--package-path", root] + build_tests + list(settings.flags)


def test_command(root, args):
    return ["swift", "test", "--package-path", root] + list(args)


def plan_command(root, settings):
    return build_command(root, settings._replace(flags=["--print-manifest-job-graph"] + list(settings.flags)))


def clone_command(source, target):
    """`-c` makes an APFS clone (copy-on-write, no disk space). Only macOS has it."""
    return ["cp", "-cpR", source, target]


class ToolchainError(Exception):
    """A step failed, and nap cannot go on without it."""

    def __init__(self, step, returncode):
        super().__init__("%s failed (exit code %d)" % (step, returncode))


def run_step(argv, step):
    """Run a command and drop its output. Its error text goes to the terminal.

    If the command fails, raise a ToolchainError that names the STEP.
    """
    returncode = subprocess.run(argv, stdout=subprocess.DEVNULL).returncode
    if returncode != 0:
        raise ToolchainError(step, returncode)


class Toolchain:
    """The real toolchain.

    `plan` and `clone` raise a ToolchainError if they fail, because a restore must
    stop there. `build` and `test` return the finished process, because the exit
    code is the result that the user asked for.
    A program that is missing raises an OSError.

    `build` and `plan` get the Settings of `flags.py`.

    `hashing`: does swift-driver know the file hashing flag? With None, we ask it.
    With False, nap uses a new toolchain like an old one. The slow tests need this.
    """

    def __init__(self, hashing=None):
        self._hashing = hashing

    def supports_hashing(self):
        """Does the installed swift-driver know `-enable-incremental-file-hashing`?

        The flag is new. Swift 6.1 (Xcode 16.4) does not know it; Swift 6.3 (Xcode 26) does.
        We type-check an empty file with it. No SDK is needed (`-parse-stdlib`).
        Without the flag, `restore` copies file times from the donor instead (`filetimes`).

        This starts `swiftc` at most once. The object remembers the answer.
        """
        if self._hashing is None:
            with tempfile.TemporaryDirectory() as tmp:
                source = os.path.join(tmp, "empty.swift")
                with open(source, "w"):
                    pass
                r = subprocess.run(
                    ["swiftc", "-parse-stdlib", "-typecheck", HASHING_FLAG, source],
                    capture_output=True, text=True,
                )
            self._hashing = r.returncode == 0
        return self._hashing

    def build(self, root, settings, capture=False):
        """Build ROOT. With CAPTURE, the process holds the output. Without it, the terminal shows it."""
        return subprocess.run(build_command(root, settings), capture_output=capture, text=True)

    def test(self, root, args, capture=False):
        """Run the tests of ROOT. ARGS are the flags of the build and the arguments for `swift test`."""
        return subprocess.run(test_command(root, args), capture_output=capture, text=True)

    def plan(self, root, settings):
        """Write the build manifest of ROOT, and compile nothing. If it fails, an old manifest can stay."""
        run_step(plan_command(root, settings), "planning the build in %s" % root)

    def clone(self, source, target):
        """Clone the folder SOURCE to TARGET, which must not exist. If it fails, a part of TARGET can stay.

        If TARGET is a symlink to a folder, the clone goes into that folder.
        """
        run_step(clone_command(source, target), "copying %s" % source)
