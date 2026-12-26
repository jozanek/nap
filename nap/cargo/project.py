"""What nap knows about a cargo project: its build folder, the locks, its own packages and its settings."""
import contextlib
import fcntl
import glob
import os
import re
import shutil

TARGET = "target"
# cargo 1.100 and newer hold both locks while they build. An older cargo knows only the second one.
CARGO_LOCKS = (".cargo-build-lock", ".cargo-lock")
WRAPPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nap-rustc")


class CargoError(Exception):
    pass


class Busy(CargoError):
    """Another process holds a lock, and the caller does not want to wait."""


def is_project(root):
    """Is ROOT a cargo project? A folder that is also a Swift package counts as a Swift package."""
    return (os.path.isfile(os.path.join(root, "Cargo.toml"))
            and not os.path.isfile(os.path.join(root, "Package.swift")))


def profiles(target):
    """The folders in TARGET where cargo builds: `debug`, `release`, `<triple>/debug` and so on."""
    start = glob.escape(target)
    return [
        os.path.dirname(lock)
        for depth in (["*"], ["*", "*"])
        for lock in sorted(glob.glob(os.path.join(start, *depth, ".cargo-lock")))
    ]


def birth(target):
    """The time when TARGET got its first profile folder. If it has none, no file is newer than the result.

    A newer file comes from a command in this worktree. `restore` makes the profile folders when no build runs in
    the donor, and the files from there keep their older times. The time of the folder TARGET does not tell us
    this: `restore` makes it first, and only then waits for a build in the donor.
    """
    return min((os.stat(profile).st_birthtime for profile in profiles(target)), default=float("inf"))


def cargo_locks(target):
    """The lock files of all cargo commands that can write in TARGET."""
    return [os.path.join(profile, name) for profile in profiles(target) for name in CARGO_LOCKS]


@contextlib.contextmanager
def locked(paths, *, exclusive, log, wait=True):
    """Hold a lock on each of PATHS (files or folders). Wait if another process holds one.

    `exclusive`: we write. Without it we only read, and other readers can go on.
    While we wait, we hold no lock. So two commands never wait for each other.
    `wait`: with False, raise Busy in place of the wait.
    """
    kind = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    files = {}
    try:
        for path in paths:
            files[path] = os.open(path, os.O_RDONLY if os.path.isdir(path) else os.O_RDONLY | os.O_CREAT, 0o644)
        busy = _first_busy(files, kind)
        while busy:
            folder = busy if os.path.isdir(busy) else os.path.dirname(busy)
            if not wait:
                raise Busy("another cargo or nap command runs in %s" % folder)
            log("waiting for another cargo or nap command in %s" % folder)
            for f in files.values():
                fcntl.flock(f, fcntl.LOCK_UN)
            fcntl.flock(files[busy], kind)
            busy = _first_busy(files, kind)
        yield
    finally:
        for f in files.values():
            os.close(f)


def _first_busy(files, kind):
    """Lock FILES in their order. Return the first path that another process holds, or None if we hold them all."""
    for path, f in files.items():
        try:
            fcntl.flock(f, kind | fcntl.LOCK_NB)
        except BlockingIOError:
            return path
    return None


def own_packages(*roots):
    """The names of the packages that live in the repository, from the Cargo.lock of each of ROOTS.

    Cargo.lock names a `source` for every package from a registry or from a git URL.
    A package from a folder has none.
    """
    names = set()
    for root in roots:
        try:
            with open(os.path.join(root, "Cargo.lock"), encoding="utf-8") as f:
                parts = re.split(r"^\[\[(.*)\]\]$", f.read(), flags=re.M)
        except FileNotFoundError:
            continue
        for title, body in zip(parts[1::2], parts[2::2]):
            fields = dict(re.findall(r'^(name|source) = "(.*)"$', body, re.M))
            if title == "package" and "source" not in fields:
                names.add(fields["name"])
    return names


def delete_units(target, packages):
    """Delete the units of PACKAGES in TARGET, so that cargo compiles them again. Their incremental data stays."""
    # Rust 1.100 and newer: build/<package>/<hash>. Before: build/<package>-<hash> and .fingerprint/<package>-<hash>.
    old_name = re.compile("(%s)-[0-9a-f]{16}" % "|".join(map(re.escape, packages)))
    for profile in profiles(target):
        for folder in (os.path.join(profile, name) for name in ("build", ".fingerprint")):
            for name in os.listdir(folder) if os.path.isdir(folder) else []:
                if name in packages or old_name.fullmatch(name):
                    shutil.rmtree(os.path.join(folder, name))


def _configs(root):
    """The config files that cargo reads in ROOT, as (the folder that holds `.cargo`, the text). The first one wins."""
    folder, folders = os.path.realpath(root), []
    while folder not in folders:
        folders.append(folder)
        folder = os.path.dirname(folder)
    homes = [os.path.join(f, ".cargo") for f in folders]
    homes.append(os.environ.get("CARGO_HOME") or os.path.expanduser("~/.cargo"))
    for home in homes:
        for name in ("config", "config.toml"):
            try:
                with open(os.path.join(home, name), encoding="utf-8") as f:
                    yield os.path.dirname(home), f.read()
            except OSError:
                continue


def _setting(name, text):
    """The value of the setting NAME in the TEXT of a config file, or None. The name must be unique in cargo."""
    found = re.search(r"""^[^#\n]*\b%s\s*=\s*["']([^"'\n]*)["']""" % name, text, re.M)
    return found and found.group(1)


def rustc_wrapper(root):
    """The program that cargo starts in place of rustc in ROOT. Empty if there is none."""
    for name in ("RUSTC_WRAPPER", "CARGO_BUILD_RUSTC_WRAPPER"):
        if name in os.environ:
            return os.environ[name]
    values = (_setting("rustc-wrapper", text) for _, text in _configs(root))
    return next((value for value in values if value is not None), "")


def uses_our_wrapper(root):
    return os.path.basename(rustc_wrapper(root)) == os.path.basename(WRAPPER)


def vendor_folder(root):
    """The folder in ROOT where cargo finds the dependencies (`cargo vendor`), or None."""
    for folder, text in _configs(root):
        value = _setting("directory", text)
        path = value and os.path.normpath(os.path.join(folder, value))
        if path and path.startswith(os.path.realpath(root) + os.sep):
            return path
    return None
