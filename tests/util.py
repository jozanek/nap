import json
import os
import subprocess
from unittest import mock

from nap.swift import argshash
from nap.swift.flags import HASHING_FLAG
from nap.swift.manifest import manifest_path
from nap.swift.options import Table

CHECKOUT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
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


def git(folder, *args):
    """Run git in FOLDER with a test user. Return its output."""
    r = subprocess.run(["git", "-C", folder, "-c", "user.name=t", "-c", "user.email=t@example.com"] + list(args),
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout.strip()


def warnings_in(lines):
    """The lines that a `log` function got and that start with "warning:"."""
    return [line for line in lines if line.startswith("warning:")]


def read(path, mode="rb"):
    with open(path, mode) as f:
        return f.read()


def write(path, data, mode="wb"):
    with open(path, mode) as f:
        f.write(data)


def put(path, text=""):
    """Write TEXT to PATH, and make the folder first. Return PATH."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write(path, text, "w")
    return path


def copy(src, dst):
    write(dst, read(src))


def files(folder):
    """The paths of all files in FOLDER."""
    return {os.path.relpath(os.path.join(parent, name), folder)
            for parent, _, names in os.walk(folder) for name in names}


# A made-up build. `FakeToolchain` writes its files with these helpers too.


def compile_args(root, module, package, extra=()):
    """The arguments of `swiftc` for a module compile in ROOT. The words in EXTRA are at the end."""
    build = os.path.join(root, ".build", "debug", module + ".build")
    return [
        "-module-name", module,
        "-output-file-map", build + "/output-file-map.json",
        "-incremental", "-c", "@" + build + "/sources",
        "-I", root + "/.build/debug/Modules",
        "-package-name", package,
    ] + list(extra)


def module_text(module, args, sources):
    """The manifest text of a module compile."""
    return '  "C.%s":\n    tool: shell\n    inputs: %s\n    args: %s\n' % (
        module, json.dumps(sources), json.dumps([SWIFTC] + args))


def structure_text(root, folders):
    """The manifest text of `PackageStructure`. It lists the target folders FOLDERS."""
    inputs = list(folders) + [root + "/Package.swift"]
    return '  "PackageStructure":\n    tool: package-structure-tool\n    inputs: %s\n' % json.dumps(inputs)


def write_manifest(root, commands):
    """Write a new manifest for ROOT with the text COMMANDS."""
    os.makedirs(os.path.join(root, ".build"), exist_ok=True)
    write(manifest_path(root), "commands:\n" + commands, "w")


def make_root(base, name, extra=(), structure=True, folders=()):
    """A root with the module `M` in the target folder `Sources/M`. Without STRUCTURE, no `PackageStructure`.

    FOLDERS are more folders that `PackageStructure` lists.
    """
    root = os.path.join(base, name)
    args = compile_args(root, "M", PACKAGE_NAMES[name], [HASHING_FLAG] + list(extra))
    # One source in the target folder is enough. The other one is generated, like `resource_bundle_accessor.swift`.
    sources = [root + "/Sources/M/M.swift", root + "/.build/debug/M.build/derived.swift"]
    structure_command = structure_text(root, [root + "/Sources/M/"] + list(folders)) if structure else ""
    write_manifest(root, structure_command + module_text("M", args, sources))
    os.makedirs(os.path.dirname(priors_of(root)))
    return root, args


def add_module(root, module, package, sources):
    """Add a module compile to the manifest of ROOT. Return its arguments."""
    args = compile_args(root, module, package, [HASHING_FLAG])
    write(manifest_path(root), module_text(module, args, sources), "a")
    os.makedirs(os.path.dirname(priors_of(root, module)))
    return args


def priors_of(root, module="M"):
    return os.path.join(root, ".build", "debug", module + ".build", "primary.priors")


def arguments_hash(args):
    """The hash that swift-driver would write into the build record for ARGS."""
    return argshash.compute_hash(TABLE, args, argshash.swift_driver_path(SWIFTC))


def write_priors(root, args, module="M"):
    """A build record: some bytes, a path, a file hash, and the arguments hash. Return the arguments hash."""
    h = arguments_hash(args)
    source = os.fsencode(root) + b"/Sources/M/M.swift\x00"
    os.makedirs(os.path.dirname(priors_of(root, module)), exist_ok=True)
    write(priors_of(root, module), b"DDEP\x00" + source + b"f" * 64 + b"\x01" + h.encode() + b"\x02tail")
    return h


def hide_cargo_settings(test, home, **values):
    """In TEST, hide the cargo settings of the user. HOME is the new CARGO_HOME, and VALUES are more variables."""
    ours = {name: value for name, value in os.environ.items() if not name.startswith(("CARGO_", "RUSTC_", "RUSTFLAGS"))}
    ours.pop("CI", None)  # with CI, cargo 1.99 and newer make no incremental data
    ours.update(values, CARGO_HOME=home)
    patch = mock.patch.dict(os.environ, ours, clear=True)
    patch.start()
    test.addCleanup(patch.stop)
