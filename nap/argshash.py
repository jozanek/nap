"""The arguments hash of swift-driver.

swift-driver keeps one hash of its command line in `<Module>.build/primary.priors`.
When the next run has a different hash, the driver drops all incremental state
and compiles every file again. To reuse a build folder in another folder, we
must write the right hash for the new command line. So we compute it here.

The hash is the SHA-256 of a string. The string is the concatenation (no
separator) of the text of every option that affects an incremental build,
without the input files. See `describe()` for the text of one option.

One fact is easy to miss. The `swiftc` front end starts swift-driver with two
extra options in front: `-Xfrontend -new-driver-path -Xfrontend <swift-driver>`.
They are part of the hash. `driver_prefix()` adds them.
"""
import hashlib
import os
import shlex

_SAFE = frozenset(b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_/:@%+=.,")


class ParseError(Exception):
    """The command line has an option that the table does not know."""


def shell_escape(s):
    """Quote a string like swift-tools-support-core `spm_shellEscaped()`."""
    if all(c in _SAFE for c in s.encode("utf-8")):
        return s
    return "'" + s.replace("'", "'\\''") + "'"


def expand_response_files(args):
    """Replace every `@file` argument by the arguments in the file."""
    out = []
    for a in args:
        if a.startswith("@") and os.path.isfile(a[1:]):
            with open(a[1:], encoding="utf-8") as f:
                out.extend(expand_response_files(shlex.split(f.read())))
        else:
            out.append(a)
    return out


def parse(table, args):
    """Split a command line into (spelling, kind, argument) like swift-driver.

    `argument` is None for a flag, a string, or a list of strings.
    """
    parsed = []
    i = 0
    n = len(args)
    while i < n:
        a = args[i]
        i += 1
        if a == "":
            continue
        if a == "-" or a[0] != "-":
            parsed.append(("<input>", "input", a))
            continue
        spelling = table.match(a)
        if spelling is None:
            raise ParseError("unknown argument: %r" % a)
        kind = table.opts[spelling]["kind"]
        if kind == "input":
            parsed.append((spelling, "input", a))
        elif kind == "commaJoined":
            parsed.append((spelling, kind, [x for x in a[len(spelling):].split(",") if x]))
        elif kind == "flag":
            if a != spelling:
                raise ParseError("unknown argument: %r" % a)
            parsed.append((spelling, kind, None))
        elif kind == "joined":
            parsed.append((spelling, kind, a[len(spelling):]))
        elif kind == "joinedOrSeparate":
            rest = a[len(spelling):]
            if rest:
                parsed.append((spelling, kind, rest))
            else:
                if i == n:
                    raise ParseError("missing argument for %r" % a)
                parsed.append((spelling, kind, args[i]))
                i += 1
        elif kind == "remaining":
            if a != spelling:
                raise ParseError("unknown argument: %r" % a)
            parsed.extend(("<input>", "input", x) for x in args[i:])
            i = n
        elif kind == "separate":
            if a != spelling:
                raise ParseError("unknown argument: %r" % a)
            if i == n:
                raise ParseError("missing argument for %r" % a)
            parsed.append((spelling, kind, args[i]))
            i += 1
        elif kind == "multiArg":
            count = table.opts[spelling]["numArgs"]
            if a != spelling or i + count > n:
                raise ParseError("bad multi-argument option: %r" % a)
            parsed.append((spelling, kind, args[i:i + count]))
            i += count
        else:
            raise ParseError("unknown option kind %r" % kind)
    return parsed


def describe(option):
    """The text that one parsed option adds to the hash input."""
    spelling, kind, arg = option
    if kind == "commaJoined":
        return shell_escape(spelling + ",".join(arg))
    if kind == "flag":
        return spelling
    if kind == "joined":
        return shell_escape(spelling + arg)
    if kind in ("joinedOrSeparate", "separate"):
        return spelling + " " + shell_escape(arg)
    if kind in ("remaining", "multiArg"):
        return spelling + (" " + " ".join(shell_escape(x) for x in arg) if arg else "")
    raise ParseError("cannot describe kind %r" % kind)


def swift_driver_path(swiftc):
    """The swift-driver that belongs to a `swiftc` (it sits next to the real compiler)."""
    return os.path.join(os.path.dirname(os.path.realpath(swiftc)), "swift-driver")


def driver_prefix(driver_path):
    return ["-Xfrontend", "-new-driver-path", "-Xfrontend", driver_path]


def hash_input(table, args, driver_path=None):
    """The string that swift-driver hashes. `args` is the command line without the program."""
    if driver_path is not None:
        args = driver_prefix(driver_path) + list(args)
    parts = []
    for option in parse(table, expand_response_files(args)):
        spelling, kind, _ = option
        if kind == "input" or not table.affects_incremental_build(spelling):
            continue
        parts.append(describe(option))
    return "".join(parts)


def compute_hash(table, args, driver_path=None):
    return hashlib.sha256(hash_input(table, args, driver_path).encode("utf-8")).hexdigest()


def package_name(args):
    """The value of `-package-name` in a command line, or None.

    SwiftPM makes this name from the folder name. The rule has many cases
    (lowercase, odd characters, a leading digit), so we never compute it.
    We read it from the manifest of the folder.
    """
    for i, a in enumerate(args[:-1]):
        if a == "-package-name":
            return args[i + 1]
    return None


def move_args(args, from_root, to_root, package=None):
    """Rewrite a command line as if it ran in another root folder.

    `package` is the `-package-name` of that folder. With None, the option stays as it is.
    """
    out = []
    for i, a in enumerate(args):
        if package is not None and i > 0 and args[i - 1] == "-package-name":
            a = package
        out.append(a.replace(from_root, to_root))
    return out
