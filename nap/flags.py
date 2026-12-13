"""Remember the `swift build` flags of a build folder.

A restore only works if the new build uses exactly the flags of the donor
build. A person (or an agent) can easily forget one. So `nap build`
saves the flags in `.build/nap.json`. `restore` copies them to the new
folder with the rest of `.build`, and `build` and `test` read them again.
"""
import json
import os

FILE = "nap.json"
HASHING_FLAG = "-enable-incremental-file-hashing"
HASHING = ["-Xswiftc", HASHING_FLAG]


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


def path(root):
    return os.path.join(root, ".build", FILE)


def save(root, build_tests, args):
    os.makedirs(os.path.join(root, ".build"), exist_ok=True)
    with open(path(root), "w", encoding="utf-8") as f:
        json.dump({"build_tests": bool(build_tests), "flags": list(args)}, f, indent=1)


def load(root):
    """Return (build_tests, flags) or None if ROOT has no saved flags."""
    try:
        with open(path(root), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return bool(data.get("build_tests", True)), list(data.get("flags", []))
