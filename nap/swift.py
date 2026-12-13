"""Run `swift build` and `swift test` with the saved flags."""
import subprocess

from . import flags as flags_mod


class NoFlagsError(Exception):
    pass


def build_command(root, args, build_tests=True):
    return ["swift", "build", "--package-path", root] + (["--build-tests"] if build_tests else []) + list(args)


def test_command(root, args, extra=()):
    return ["swift", "test", "--package-path", root] + list(args) + list(extra)


def build(root, raw_flags=None, build_tests=True, capture=False, extra=()):
    """Build ROOT. Flags given by the caller are saved; otherwise the saved flags are used.

    The file hashing flag is always added, because a restore needs it.
    `extra` flags are used for this run only (for example `-Xswiftc -v`); they must
    not change the compiler command line, or the next build will compile in full.
    Returns the finished process.
    """
    if raw_flags:
        args = flags_mod.ensure_hashing(flags_mod.split_flags(raw_flags))
    else:
        saved = flags_mod.load(root)
        if saved:
            build_tests, args = saved
        else:
            args = flags_mod.ensure_hashing([])
    flags_mod.save(root, build_tests, args)
    return subprocess.run(build_command(root, list(args) + list(extra), build_tests), capture_output=capture, text=True)


def test(root, extra=(), capture=False):
    """Run `swift test` in ROOT with the saved flags."""
    saved = flags_mod.load(root)
    if not saved:
        raise NoFlagsError("%s has no saved flags. Run `nap build %s` first." % (root, root))
    _, args = saved
    return subprocess.run(test_command(root, args, extra), capture_output=capture, text=True)
