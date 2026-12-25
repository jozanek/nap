import json
import os
import subprocess
from unittest import mock

from nap import argshash
from nap.options import Table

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


def hide_cargo_settings(test, home, **values):
    """In TEST, hide the cargo settings of the user. HOME is the new CARGO_HOME, and VALUES are more variables."""
    ours = {name: value for name, value in os.environ.items() if not name.startswith(("CARGO_", "RUSTC_", "RUSTFLAGS"))}
    ours.pop("CI", None)  # with CI, cargo 1.99 and newer make no incremental data
    ours.update(values, CARGO_HOME=home)
    patch = mock.patch.dict(os.environ, ours, clear=True)
    patch.start()
    test.addCleanup(patch.stop)
