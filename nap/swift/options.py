"""The table of swift-driver options.

The arguments hash needs two facts about every option: how its argument is
written (the kind), and whether it affects an incremental build. Both come
from `Options.swift` in the swift-driver source. We keep a copy as JSON in
`data/swift-driver-options.json`.

If your toolchain is newer, make a new table with `nap gen-options`.
"""
import json
import os
import re

DEFAULT_TABLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "swift-driver-options.json")

_OPTION = re.compile(r'Option\("((?:[^"\\]|\\.)*)", \.(\w+)')


def generate(options_swift, out):
    """Read swift-driver's Options.swift and write the table as JSON."""
    table = {}
    with open(options_swift, encoding="utf-8") as f:
        for line in f:
            m = _OPTION.search(line)
            if not m or "public static let" not in line:
                continue
            spelling, kind = m.group(1), m.group(2)
            head = line.split("helpText:")[0]
            attrs = re.search(r"attributes: \[([^\]]*)\]", head)
            names = [a.strip().lstrip(".") for a in attrs.group(1).split(",")] if attrs else []
            num = re.search(r"numArgs: (\d+)", line)
            table[spelling] = {"kind": kind, "attrs": names, "numArgs": int(num.group(1)) if num else 0}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(table, f, indent=0, sort_keys=True)
    return len(table)


class Table:
    """Options as swift-driver sees them."""

    def __init__(self, path=None):
        with open(path or DEFAULT_TABLE, encoding="utf-8") as f:
            raw = json.load(f)
        # swift-driver ignores the options that only the frontend knows.
        self.opts = {s: o for s, o in raw.items() if "noDriver" not in o["attrs"]}
        self._lengths = sorted({len(s) for s in self.opts}, reverse=True)

    def match(self, arg):
        """The longest option spelling that is a prefix of `arg`, or None."""
        for n in self._lengths:
            if n <= len(arg) and arg[:n] in self.opts:
                return arg[:n]
        return None

    def affects_incremental_build(self, spelling):
        return "doesNotAffectIncrementalBuild" not in self.opts[spelling]["attrs"]
