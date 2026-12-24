"""Read the SwiftPM build manifest, `.build/debug.yaml` (or `release.yaml`).

SwiftPM writes this file for llbuild. Every compile and link command is in it
with its full command line, exactly as SwiftPM will run it. That is what we
need to compute the arguments hash.

`swift build --print-manifest-job-graph` writes a new manifest and builds
nothing. We use it to get the command lines of a worktree before its first build.
"""
import json
import os
import re

_COMMAND = re.compile(r'^  "(?P<name>[^"]+)":\s*$')
_FIELD = re.compile(r"^    (?P<key>[A-Za-z][\w-]*): (?P<value>.*?)\s*$")
_JSON_FIELDS = ("inputs", "outputs", "args", "description")


class NoManifest(Exception):
    """The folder has no build manifest, so it was not built (or the build folder is gone)."""

    def __init__(self, path):
        super().__init__(path)
        self.path = path


def manifest_path(root, configuration="debug"):
    return os.path.join(root, ".build", configuration + ".yaml")


def read_commands(path):
    """Return the commands of a manifest as a list of dicts."""
    commands = []
    current = None
    try:
        f = open(path, encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):  # NotADirectoryError: ROOT or ROOT/.build is a file
        raise NoManifest(path) from None
    with f:
        for line in f:
            m = _COMMAND.match(line)
            if m:
                current = {"name": m.group("name")}
                commands.append(current)
                continue
            m = _FIELD.match(line)
            if m and current is not None:
                key, value = m.group("key"), m.group("value")
                if key in _JSON_FIELDS:
                    try:
                        value = json.loads(value)
                    except ValueError:
                        continue
                current[key] = value
    return commands


def _compile_argv(command):
    """The command line of a Swift module compile, or None for any other command."""
    argv = command.get("args")
    if argv and "-module-name" in argv and "-output-file-map" in argv and "-incremental" in argv:
        return argv
    return None


def compile_commands(path):
    """The command lines (a list of strings, program first) of the Swift module compiles."""
    for c in read_commands(path):
        argv = _compile_argv(c)
        if argv:
            yield argv


def nothing_to_restore(name):
    """What to say if `compile_commands` finds nothing in the build of the folder NAME."""
    return (
        "%s has no Swift module that compiles file by file, so a restore saves nothing. A release build is always "
        "like this. To make a debug build, give all its flags: `nap build %s -- FLAGS` (`-c debug` if it has none)."
        % (name, name)
    )


def root_compile_commands(path):
    """The command lines of the Swift module compiles of the root package.

    The `PackageStructure` command lists the target folders of the root package:
    its inputs that end in `/`. It also lists the output folders of prebuild
    plugins, for dependencies too. These are in `.build`, so we ignore every
    source in `.build`. A module with another `.swift` input in a listed folder
    belongs to the root package. One such input is enough, because the module
    can also have generated sources. A module that has only generated sources
    (the runner of the tests) is not found.

    Without `PackageStructure` we cannot tell, and no module is found.
    """
    commands = read_commands(path)
    build = os.path.dirname(path) + "/"
    folders = tuple(
        i for c in commands if c["name"] == "PackageStructure" for i in c.get("inputs", []) if i.endswith("/")
    )
    for c in commands:
        argv = _compile_argv(c)
        sources = [i for i in c.get("inputs", []) if i.endswith(".swift") and not i.startswith(build)]
        # With no folders, `startswith` is always False.
        if argv and any(i.startswith(folders) for i in sources):
            yield argv


def link_outputs(path):
    """The files that the link commands write."""
    files = []
    for c in read_commands(path):
        if str(c.get("description", "")).startswith("Linking "):
            files.extend(o for o in c.get("outputs", []) if not o.startswith("<"))
    return files


def module_name(args):
    return args[args.index("-module-name") + 1]


def priors_path(args):
    """The build record of a module (`<name>.priors`) sits next to its output file map.

    swift-driver names it after the `swift-dependencies` file of the output file
    map: `primary.swiftdeps` gives `primary.priors` (SwiftPM 6.3), and
    `master.swiftdeps` gives `master.priors` (SwiftPM 6.1). If we cannot read the
    map (for example before the first build), we use `primary.priors`.
    """
    for i, a in enumerate(args):
        if a == "-output-file-map":
            ofm = args[i + 1]
            name = "primary"
            try:
                with open(ofm, encoding="utf-8") as f:
                    deps = json.load(f).get("", {}).get("swift-dependencies")
                if deps:
                    name = os.path.splitext(os.path.basename(deps))[0]
            except (OSError, ValueError, AttributeError):
                pass
            return os.path.join(os.path.dirname(ofm), name + ".priors")
    return None
