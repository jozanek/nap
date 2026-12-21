"""What nap needs from the Mac: the Swift toolchain, and the clone of a folder.

The functions that need it get a `Toolchain` as a parameter. The fast tests give
them another one, `tests/fake_toolchain.py`, so they need no Swift and no macOS.

`git` is not here. It runs on every machine, so the tests use the real one.
"""
import os
import subprocess
import tempfile

from .flags import HASHING_FLAG


def build_command(root, flags, build_tests=True):
    return ["swift", "build", "--package-path", root] + (["--build-tests"] if build_tests else []) + list(flags)


def test_command(root, args):
    return ["swift", "test", "--package-path", root] + list(args)


def plan_command(root, flags, build_tests=True):
    return build_command(root, ["--print-manifest-job-graph"] + list(flags), build_tests)


def clone_command(source, target):
    """`-c` makes an APFS clone (copy-on-write, no disk space). Only macOS has it."""
    return ["cp", "-cpR", source, target]


class Toolchain:
    """The real toolchain.

    `build`, `test`, `plan` and `clone` return the finished process. They do not
    raise an error for an exit code, so the caller must look at `returncode`.
    A program that is missing raises an OSError.
    """

    def __init__(self):
        self._hashing = None  # not asked yet

    def supports_hashing(self):
        """Does the installed swift-driver know `-enable-incremental-file-hashing`?

        The flag is new. Swift 6.1 (Xcode 16.4) does not know it; Swift 6.3 (Xcode 26) does.
        We type-check an empty file with it. No SDK is needed (`-parse-stdlib`).
        Without the flag, `restore` copies file times from the donor instead (`filetimes`).

        This starts `swiftc` once. The object remembers the answer.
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

    def build(self, root, flags, build_tests=True, capture=False):
        """Build ROOT. With CAPTURE, the process holds the output. Without it, the terminal shows it."""
        return subprocess.run(build_command(root, flags, build_tests), capture_output=capture, text=True)

    def test(self, root, args, capture=False):
        """Run the tests of ROOT. ARGS are the flags of the build and the arguments for `swift test`."""
        return subprocess.run(test_command(root, args), capture_output=capture, text=True)

    def plan(self, root, flags, build_tests=True):
        """Write the build manifest of ROOT, and compile nothing. Only the error text goes to the terminal."""
        return subprocess.run(plan_command(root, flags, build_tests), stdout=subprocess.DEVNULL)

    def clone(self, source, target):
        """Clone the folder SOURCE to TARGET, which must not exist. If it fails, a part of TARGET can stay.

        If TARGET is a symlink to a folder, the clone goes into that folder.
        """
        return subprocess.run(clone_command(source, target), stdout=subprocess.DEVNULL)
