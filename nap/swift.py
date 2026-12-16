"""Run `swift build` and `swift test` with the saved flags."""
import os
import subprocess
import tempfile

from . import flags as flags_mod


class NoFlagsError(Exception):
    pass


def supports_hashing():
    """Does the installed swift-driver know `-enable-incremental-file-hashing`?

    The flag is new. Swift 6.1 (Xcode 16.4) does not know it; Swift 6.3 (Xcode 26) does.
    We type-check an empty file with it. No SDK is needed (`-parse-stdlib`).
    Without the flag, `restore` copies file times from the donor instead (`filetimes`).
    """
    with tempfile.TemporaryDirectory() as tmp:
        source = os.path.join(tmp, "empty.swift")
        with open(source, "w"):
            pass
        r = subprocess.run(
            ["swiftc", "-parse-stdlib", "-typecheck", flags_mod.HASHING_FLAG, source],
            capture_output=True, text=True,
        )
    return r.returncode == 0


def build_command(root, args, build_tests=True):
    return ["swift", "build", "--package-path", root] + (["--build-tests"] if build_tests else []) + list(args)


def test_command(root, args, extra=()):
    return ["swift", "test", "--package-path", root] + list(args) + list(extra)


def build(root, raw_flags=None, build_tests=None, capture=False, extra=(), hashing=None):
    """Build ROOT. Flags given by the caller are saved; otherwise the saved flags are used.

    `build_tests`: build the test targets. None uses the saved choice; with no
    saved flags, or with flags given by the caller, None means True.

    The flags are saved after a build that worked. If the build fails, swift may
    not know a flag, and a saved bad flag would break every later build, test
    and restore. A failed build keeps the flags that were saved before.

    If the toolchain knows the file hashing flag, it is always added, because a
    restore needs it. `hashing=False` leaves it out (older toolchains do this by themselves).
    `extra` flags are used for this run only (for example `-Xswiftc -v`); they must
    not change the compiler command line, or the next build will compile in full.
    Returns the finished process.
    """
    use_hashing = supports_hashing() if hashing is None else hashing
    saved_tests = True
    if raw_flags:
        args = flags_mod.split_flags(raw_flags)
        if use_hashing:
            args = flags_mod.ensure_hashing(args)
    else:
        saved = flags_mod.load(root)
        if saved:
            saved_tests, args = saved
        else:
            args = flags_mod.ensure_hashing([]) if use_hashing else []
    if build_tests is None:
        build_tests = saved_tests
    result = subprocess.run(build_command(root, list(args) + list(extra), build_tests), capture_output=capture, text=True)
    if result.returncode == 0:
        flags_mod.save(root, build_tests, args)
    return result


def test(root, extra=(), capture=False):
    """Run `swift test` in ROOT with the saved flags."""
    saved = flags_mod.load(root)
    if not saved:
        raise NoFlagsError("%s has no saved flags. Run `nap build %s` first." % (root, root))
    _, args = saved
    return subprocess.run(test_command(root, args, extra), capture_output=capture, text=True)
