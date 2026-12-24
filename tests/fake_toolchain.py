"""A toolchain for the fast tests. It starts no Swift, and it works on every system.

It acts like a small SwiftPM. A package has one module, `M`, and the files that
`plan` and `build` write are the ones that nap reads.

Use it to find errors in the steps of nap: their order, which flags are saved
where, and the cleanup after a failed step. It cannot find an error in the
arguments hash, because it uses nap's own code for it. The tests with real builds
(`test_integration.py`) do that. `Contract` in `test_toolchain.py` runs the same
tests with this toolchain and with the real one. If you teach the fake something
new about SwiftPM, add a test there.
"""
import json
import os
import re
import subprocess
import sys

from nap import argshash
from nap.options import Table
from nap.toolchain import ToolchainError, clone_command, run_step

SWIFTC = "/t/usr/bin/swiftc"
MODULE = "M"


def _build_folder(root):
    return os.path.join(root, ".build", "debug", MODULE + ".build")


def manifest_path(root):
    return os.path.join(root, ".build", "debug.yaml")


def record_path(root):
    """The build record of the module. swift-driver writes it, and `restore` puts the new hash into it."""
    return os.path.join(_build_folder(root), "primary.priors")


def _package_name(root):
    """The `-package-name` for the folder ROOT. This follows SwiftPM only for the folder names in our tests."""
    return re.sub(r"^\d", "_", re.sub(r"\W", "_", os.path.basename(root)).lower())


def _compiler_words(flags):
    """The words that FLAGS add to the arguments of `swiftc`. We know only `-Xswiftc WORD`.

    Any other flag is an error. SwiftPM changes the arguments for many of them (for
    example `-Xcc`, `--sanitize` and `-c release`). If we ignored such a flag, a test
    could pass with a result that a real build does not give.
    """
    flags = list(flags)
    options, words = flags[::2], flags[1::2]
    if len(options) != len(words) or set(options) - {"-Xswiftc"}:
        raise ValueError("the fake toolchain knows only `-Xswiftc WORD`, not `%s`" % " ".join(flags))
    return words


def compile_args(root, flags):
    """The arguments of `swiftc` for the module. The words after `-Xswiftc` in FLAGS are at the end."""
    folder = _build_folder(root)
    return [
        "-module-name", MODULE,
        "-output-file-map", folder + "/output-file-map.json",
        "-incremental", "-c", "@" + folder + "/sources",
        "-I", root + "/.build/debug/Modules",
        "-package-name", _package_name(root),
    ] + _compiler_words(flags)


def arguments_hash(root, flags):
    """The hash that swift-driver would write into the build record of ROOT."""
    return argshash.compute_hash(Table(), compile_args(root, flags), argshash.swift_driver_path(SWIFTC))


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def _write_manifest(root, flags):
    folder = root + "/Sources/" + MODULE + "/"
    text = (
        "commands:\n"
        '  "PackageStructure":\n    tool: package-structure-tool\n    inputs: %s\n'
        '  "C.%s":\n    tool: shell\n    inputs: %s\n    args: %s\n'
    ) % (
        json.dumps([folder, root + "/Package.swift"]),
        MODULE, json.dumps([folder + MODULE + ".swift"]), json.dumps([SWIFTC] + compile_args(root, flags)),
    )
    _write(manifest_path(root), text.encode("utf-8"))


class FakeToolchain:
    """Has the same operations as `nap.toolchain.Toolchain`.

    `hashing`: does this toolchain know the file hashing flag?
    `fail`: the name of the operation that fails (`build`, `test`, `plan` or `clone`), or None.
    A failed `clone` leaves an empty TARGET, like a copy that stopped in the middle.
    `calls`: one tuple for each operation, with its name and its arguments, without `capture`.
    `supports_hashing` is not in it.
    """

    def __init__(self, hashing=True, fail=None):
        self.hashing = hashing
        self.fail = fail
        self.calls = []

    def _start(self, *call):
        """Remember the CALL. Return its exit code."""
        self.calls.append(call)
        return 1 if call[0] == self.fail else 0

    def supports_hashing(self):
        return self.hashing

    def build(self, root, flags, build_tests=True, capture=False):
        """Write the manifest and the build record of ROOT. Then ROOT is a good donor."""
        returncode = self._start("build", root, list(flags), build_tests)
        if returncode == 0:
            _write_manifest(root, flags)
            # The record holds a path and a file hash too, as a real one does.
            _write(record_path(root), b"DDEP\0" + os.fsencode(root) + b"/Sources/M/M.swift\0" + b"f" * 64 + b"\x01"
                   + arguments_hash(root, flags).encode() + b"\x02tail")
        return subprocess.CompletedProcess(["swift", "build"], returncode, stdout="", stderr="")

    def test(self, root, args, capture=False):
        returncode = self._start("test", root, list(args))
        return subprocess.CompletedProcess(["swift", "test"], returncode, stdout="", stderr="")

    def plan(self, root, flags, build_tests=True):
        """Write the manifest of ROOT, and no build record."""
        returncode = self._start("plan", root, list(flags), build_tests)
        if returncode != 0:
            raise ToolchainError("planning the build in %s" % root, returncode)
        _write_manifest(root, flags)

    def clone(self, source, target):
        """Run the real command on macOS. Other systems have no `cp -c`, so make a normal copy there."""
        returncode = self._start("clone", source, target)
        if returncode != 0:
            os.makedirs(target)
            raise ToolchainError("copying %s" % source, returncode)
        command = clone_command(source, target) if sys.platform == "darwin" else ["cp", "-pR", source, target]
        run_step(command, "copying %s" % source)
