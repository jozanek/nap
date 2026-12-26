"""One compiled Swift module of a build: its name, its package name, its build record and its arguments hash.

`manifest` knows the format of the SwiftPM manifest. This file knows what the
command line of a Swift module says. A command of nap does not read it by itself:
`load` gives the modules of a build. `compare_each` looks at the build record of
each module. Both `fix_hashes` (for `restore`) and `nap doctor` use it, so they
cannot disagree about the hash or the record.

`fix_hashes` holds the check that makes a restore safe. See "The check that
makes it safe" in docs/design.md.
"""
import functools
import json
import os

from . import argshash, manifest
from .options import Table

# The status of a module. The first two come from `compare_each`, the others from `fix_hashes`.
NO_RECORD = "no build record"
UNKNOWN_OPTION = "unknown option"
PATCHED = "patched"
ALREADY_RIGHT = "already right"
COMMAND_LINE_CHANGED = "command line changed"


class CompiledModule:
    """A Swift module that the build compiles.

    `name`: the name of the module.
    `package`: the value of `-package-name`, or None.
    `in_root`: does it have a source in a target folder of the root package?
    """

    def __init__(self, argv, in_root=False):
        """ARGV is the command line, program first."""
        self._swiftc, self._args = argv[0], argv[1:]
        self.name = self._args[self._args.index("-module-name") + 1]
        self.package = _package_name(self._args)
        self.in_root = in_root

    def has_option(self, option):
        return option in self._args

    @functools.cached_property
    def record(self):
        """The path of the build record (`<name>.priors`). It sits next to the output file map.

        swift-driver names it after the `swift-dependencies` file of the output file
        map: `primary.swiftdeps` gives `primary.priors` (SwiftPM 6.3), and
        `master.swiftdeps` gives `master.priors` (SwiftPM 6.1). If we cannot read the
        map (for example before the first build), we use `primary.priors`.
        """
        ofm = self._args[self._args.index("-output-file-map") + 1]
        name = "primary"
        try:
            with open(ofm, encoding="utf-8") as f:
                deps = json.load(f).get("", {}).get("swift-dependencies")
            if deps:
                name = os.path.splitext(os.path.basename(deps))[0]
        except (OSError, ValueError, AttributeError):
            pass
        return os.path.join(os.path.dirname(ofm), name + ".priors")

    def hash(self, table):
        """The arguments hash of the command line. Raises `argshash.ParseError` for an unknown option."""
        return self._hash(table, self._args)

    def hash_moved(self, table, from_root, to_root, package=None):
        """The arguments hash of the same command line, moved to another root folder.

        `package` is the `-package-name` there. With None, the name stays as it is.
        """
        return self._hash(table, argshash.move_args(self._args, from_root, to_root, package))

    def _hash(self, table, args):
        return argshash.compute_hash(table, args, argshash.swift_driver_path(self._swiftc))

    def record_has(self, value):
        """Does the build record hold this hash, exactly once?"""
        with open(self.record, "rb") as f:
            return f.read().count(value.encode()) == 1

    def replace_in_record(self, old_hash, new_hash):
        """Replace a hash that is in the build record exactly once. The file time stays."""
        with open(self.record, "rb") as f:
            data = f.read()
        if data.count(old_hash.encode()) != 1:
            raise ValueError("%s does not hold the hash exactly once" % self.record)
        st = os.stat(self.record)
        with open(self.record, "wb") as f:
            f.write(data.replace(old_hash.encode(), new_hash.encode()))
        os.utime(self.record, ns=(st.st_atime_ns, st.st_mtime_ns))


def _package_name(args):
    """The value of `-package-name` in a command line, or None.

    SwiftPM makes this name from the folder name. The rule has many cases
    (lowercase, odd characters, a leading digit), so we never compute it.
    We read it from the manifest of the folder.
    """
    for i, a in enumerate(args[:-1]):
        if a == "-package-name":
            return args[i + 1]
    return None


def load(root, configuration="debug"):
    """The compiled modules in the manifest of ROOT, in its order. Raises `manifest.NoManifest`."""
    commands = manifest.compile_commands(manifest.manifest_path(root, configuration))
    return [CompiledModule(argv, in_root) for argv, in_root in commands]


def compare_each(modules, compare):
    """Return a list of (module name, status), one for each module.

    COMPARE gets a module that has a build record, and it returns the status.
    An unknown option in a command line gives the status UNKNOWN_OPTION.
    """
    result = []
    for module in modules:
        if not os.path.exists(module.record):
            status = NO_RECORD
        else:
            try:
                status = compare(module)
            except argshash.ParseError:
                status = UNKNOWN_OPTION
        result.append((module.name, status))
    return result


def fix_hashes(old, new, table=None, dry_run=False, configuration="debug"):
    """Put the right arguments hash into the build records of NEW.

    For each Swift module, the hash of NEW's command line is the one we want.
    We write it only if the same command line, moved back to OLD, has the hash
    that OLD's build record holds. Then NEW's command line is OLD's command
    line in a new folder, and OLD's build record is valid for NEW.
    Otherwise the command line changed, and we leave the record alone. The
    compiler then builds that module again. This is slow but correct.

    Moving back needs OLD's `-package-name`. We read it from OLD's manifest.
    We move it only in the modules that have the name of the root package (the
    runner of the tests is one of them). A dependency can get a new name and
    keep its source paths (a git dependency in edit mode, and a path dependency
    in NEW). Moving its name back would hide the change.

    Returns a list of (module, status). Status is PATCHED, ALREADY_RIGHT,
    COMMAND_LINE_CHANGED, NO_RECORD or UNKNOWN_OPTION.
    """
    table = table or Table()
    try:
        old_packages = {module.name: module.package for module in load(old, configuration)}
    except manifest.NoManifest:
        old_packages = {}
    modules = load(new, configuration)
    # A dependency can have one of these names by chance (see "Known gaps" in docs/design.md).
    root_names = {module.package for module in modules if module.in_root} - {None}

    def compare(module):
        package = old_packages.get(module.name) if module.package in root_names else None
        # Compute both hashes before we look at the record. Each of them can find an unknown option.
        mine = module.hash(table)
        theirs = module.hash_moved(table, new, old, package)
        if module.record_has(mine):
            return ALREADY_RIGHT
        if not module.record_has(theirs):
            return COMMAND_LINE_CHANGED
        if not dry_run:
            module.replace_in_record(theirs, mine)
        return PATCHED

    return compare_each(modules, compare)
