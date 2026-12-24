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
    """Build ROOT. `flags.decide` joins the given flags and `build_tests` with the saved settings.

    The flags are saved after a build that worked. If the build fails, swift may
    not know a flag, and a saved bad flag would break every later build, test
    and restore. A failed build keeps the flags that were saved before.

    If the toolchain knows the file hashing flag, it is always there, because a
    restore needs it. `hashing=False` leaves it out (older toolchains do this by themselves).
    `extra` flags are used for this run only (for example `-Xswiftc -v`); they must
    not change the compiler command line, or the next build will compile in full.
    Returns the finished process.
    """
    use_hashing = supports_hashing() if hashing is None else hashing
    settings = flags_mod.decide(flags_mod.load(root), raw_flags, build_tests, hashing=use_hashing)
    command = build_command(root, settings.flags + list(extra), settings.build_tests)
    result = subprocess.run(command, capture_output=capture, text=True)
    if result.returncode == 0:
        flags_mod.save(root, settings)
    return result


def test(root, extra=(), capture=False, hashing=None):
    """Run `swift test` in ROOT with the flags that the next `build` would use."""
    saved = flags_mod.load(root)
    if not saved:
        raise NoFlagsError("%s has no saved flags. Run `nap build %s` first." % (root, root))
    settings = flags_mod.decide(saved, hashing=supports_hashing() if hashing is None else hashing)
    return subprocess.run(test_command(root, settings.flags, extra), capture_output=capture, text=True)
