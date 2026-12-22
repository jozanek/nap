"""How a folder was built: the flags, the test targets and the configuration.

A restore only works if the new build uses exactly the flags of the donor
build. A person (or an agent) can easily forget one. So `nap build`
saves the flags in `.build/nap.json`. `restore` copies them to the new
folder with the rest of `.build`, and `build` and `test` read them again.

`decide` holds the one rule that joins the saved settings with the given ones.
This module does not ask the toolchain. The caller says if it knows the file
hashing flag.
"""
import json
import os
from typing import List, NamedTuple

FILE = "nap.json"
HASHING_FLAG = "-enable-incremental-file-hashing"
HASHING = ["-Xswiftc", HASHING_FLAG]


class Settings(NamedTuple):
    """How a folder was built."""

    build_tests: bool
    flags: List[str]

    @property
    def configuration(self):
        """`debug` or `release`. It comes from the flags, so the two cannot contradict each other."""
        return _configuration(self.flags)


def _configuration(flags):
    """The configuration that `swift build` takes from FLAGS. The last one wins, and the default is `debug`."""
    found = "debug"
    words = iter(flags)
    for word in words:
        name, equals, value = word.partition("=")
        if name.startswith("-X"):
            # The next word is for another tool, for example `-Xswiftc -c`.
            if not equals:
                next(words, None)
        elif name in ("-c", "--configuration"):
            found = value if equals else next(words, found)
    return found


def split_flags(raw):
    """Clean the flags that a person typed after `--`.

    `--build-tests` is not a flag here. It is a separate setting, because
    `swift test` does not accept it.
    """
    raw = list(raw)
    if raw and raw[0] == "--":
        raw = raw[1:]
    return [x for x in raw if x != "--build-tests"]


def ensure_hashing(args):
    """Add the file hashing flag if it is missing."""
    args = list(args)
    return args if HASHING_FLAG in args else args + HASHING


def decide(saved, given=None, build_tests=None, hashing=False):
    """Return the Settings for a build, a restore or a plan.

    `saved`: the Settings from `load`, or None.
    `given`: the flags that the caller typed. They replace the saved flags.
    `build_tests`: True or False wins. None uses the saved choice; with no saved
    settings, or with given flags, None means True.
    `hashing`: does the toolchain know the file hashing flag? If it does, the flag
    is added, also to saved flags. They can come from an older toolchain.
    """
    if given:
        base = Settings(True, split_flags(given))
    else:
        base = saved or Settings(True, [])
    return Settings(
        base.build_tests if build_tests is None else build_tests,
        ensure_hashing(base.flags) if hashing else list(base.flags),
    )


def path(root):
    return os.path.join(root, ".build", FILE)


def save(root, settings):
    os.makedirs(os.path.join(root, ".build"), exist_ok=True)
    with open(path(root), "w", encoding="utf-8") as f:
        json.dump({"build_tests": bool(settings.build_tests), "flags": list(settings.flags)}, f, indent=1)


def load(root):
    """Return the Settings of ROOT, or None if it has no saved flags."""
    try:
        with open(path(root), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return Settings(bool(data.get("build_tests", True)), list(data.get("flags", [])))


def saved_configuration(root):
    """The configuration in the saved flags of ROOT. Without saved flags, it is `debug`."""
    return decide(load(root)).configuration


def release_problem(name):
    """Why nap cannot use a release build. NAME is the folder."""
    return (
        "%s is a release build. SwiftPM compiles each module as a whole there, so a restore saves nothing. "
        "Use a donor with a debug build." % name
    )
