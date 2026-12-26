"""Build and test a folder with its saved flags."""
from . import flags as flags_mod


class NoFlagsError(Exception):
    pass


def build(toolchain, root, raw_flags=None, build_tests=None, capture=False, extra=()):
    """Build ROOT. `flags.decide` joins the given flags and `build_tests` with the saved settings.

    The flags are saved after a build that worked. If the build fails, swift may
    not know a flag, and a saved bad flag would break every later build, test
    and restore. A failed build keeps the flags that were saved before.

    If the toolchain knows the file hashing flag, it is always there, because a
    restore needs it.
    `extra` flags are used for this run only (for example `-Xswiftc -v`); they must
    not change the compiler command line, or the next build will compile in full.
    Returns the finished process.
    """
    settings = flags_mod.decide(flags_mod.load(root), raw_flags, build_tests, hashing=toolchain.supports_hashing())
    result = toolchain.build(root, settings._replace(flags=settings.flags + list(extra)), capture=capture)
    if result.returncode == 0:
        flags_mod.save(root, settings)
    return result


def test(toolchain, root, extra=(), capture=False):
    """Run `swift test` in ROOT with the flags that the next `build` would use."""
    saved = flags_mod.load(root)
    if not saved:
        raise NoFlagsError("%s has no saved flags. Run `nap build %s` first." % (root, root))
    settings = flags_mod.decide(saved, hashing=toolchain.supports_hashing())
    return toolchain.test(root, settings.flags + list(extra), capture=capture)
