"""A cargo project with a build folder, made of a few small files. No cargo is needed.

`app` and `helper` are the repository's own packages. `dep` comes from a registry.
"""
import os

from .util import put

HASH = "0123456789abcdef"  # cargo names a unit like this
LOCK = """version = 4

[[package]]
name = "app"
version = "0.1.0"
dependencies = [
 "dep",
 "helper",
]

[[package]]
name = "dep"
version = "1.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"

[[package]]
name = "helper"
version = "0.1.0"
"""


def make_project(root):
    put(os.path.join(root, "Cargo.toml"))
    put(os.path.join(root, "Cargo.lock"), LOCK)


def make_build(root, profile="debug", old_layout=False):
    """Make ROOT/target with one unit of each package. OLD_LAYOUT: the folders of cargo before 1.100."""
    target = os.path.join(root, "target")
    names = ["CACHEDIR.TAG", ".rustc_info.json"]
    names += [os.path.join(profile, name) for name in (
        ".cargo-lock", ".cargo-build-lock", "app", "incremental/app-1/s-1/dep-graph.bin")]
    for package in ("app", "dep", "helper"):
        values = {"package": package, "hash": HASH}
        if old_layout:
            unit = (".fingerprint/%(package)s-%(hash)s/state", "build/%(package)s-%(hash)s/output",
                    "deps/lib%(package)s-%(hash)s.rlib")
        else:
            unit = ("build/%(package)s/%(hash)s/fingerprint/state", "build/%(package)s/%(hash)s/out/lib%(package)s.rlib")
        names += [os.path.join(profile, name % values) for name in unit]
    for name in names:
        put(os.path.join(target, name))


def files(folder):
    """The paths of all files in FOLDER."""
    return {os.path.relpath(os.path.join(parent, name), folder)
            for parent, _, names in os.walk(folder) for name in names}
