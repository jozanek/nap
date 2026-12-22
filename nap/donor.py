"""Judge a donor (OLD) and the folder that gets its build (NEW).

`restore`, `new` and `status` all use `check`, so they find the same problems in
the same order. Each command decides only what to do with the verdict: `restore`
stops, `new` stops before it changes git, and `status` prints it.
"""
import os
from typing import List, NamedTuple

from . import flags as flags_mod, manifest, relocate

PROBLEM = "problem"  # `restore` stops
WARNING = "warning"  # `restore` goes on


class Finding(NamedTuple):
    kind: str
    text: str
    # Can --force skip this problem? Only if the restore is still correct, but slow.
    forceable: bool = False


class Verdict(NamedTuple):
    """The findings of `check`, in the order of the checks."""

    findings: List[Finding]

    def error(self, force=False):
        """The text to stop with, or None. It holds every problem that FORCE does not skip."""
        stop = [f for f in self.findings if f.kind == PROBLEM and not (force and f.forceable)]
        if not stop:
            return None
        text = "\n".join(f.text for f in stop)
        return text + "\nUse --force to go on." if all(f.forceable for f in stop) else text

    def warnings(self, force=False):
        """The texts to warn with. With FORCE, a problem that it skips is a warning."""
        return [f.text for f in self.findings if f.kind == WARNING or (force and f.forceable)]


def _problem(text):
    return Finding(PROBLEM, text)


def check(old, new, *, hashing, given=None, new_exists=True):
    """Return the Verdict on a restore from OLD to NEW. This changes nothing.

    `hashing`: does the toolchain know the file hashing flag?
    `given`: the flags that the user typed. Without them, OLD needs saved flags.
    `new_exists`: False if NEW is only a plan (`nap new`). Then NEW itself is not checked.

    The order is fixed. A problem that no build can solve (the paths) comes before a
    problem that needs a new build. A check is left out if an earlier problem is the
    cause: behind a bad `.build` link, the flags and the manifest are missing too.
    """
    old, new = os.path.realpath(old), os.path.realpath(new)
    if old == new:
        return Verdict([_problem("OLD and NEW are the same folder")])
    findings = []
    build_findings = _old_build(old)
    findings += build_findings
    if new_exists:
        findings += _new_folder(new)
    problem = relocate.root_problem(old, new)
    if problem:
        findings.append(_problem(problem))
    if not build_findings:
        saved = flags_mod.load(old)
        if saved is None and not given:
            findings.append(_problem(
                "%s has no saved flags. Build it with `nap build %s`, or give the flags to `nap restore` after `--`."
                % (old, old)
            ))
        findings += _manifest(old, flags_mod.decide(saved, given, hashing=hashing).configuration, hashing)
    findings += _volumes(old, new)
    return Verdict(findings)


def _old_build(old):
    build = os.path.join(old, ".build")
    problem = relocate.build_problem(build, "OLD")
    if problem:
        return [_problem(problem)]
    if not os.path.isdir(build):
        return [_problem("There is no build folder %s. Build OLD with `nap build %s`." % (build, old))]
    return []


def _new_folder(new):
    build = os.path.join(new, ".build")
    problem = relocate.build_problem(build, "NEW")
    if problem:
        return [_problem(problem)]
    if not os.path.isdir(new):
        return [_problem("%s is not a folder" % new)]
    if os.path.exists(build):
        return [_problem("%s exists already. A restore needs NEW without a build folder." % build)]
    return []


def _manifest(old, configuration, hashing):
    """The problems of the build in OLD. A restore from it is slow, but not wrong."""
    texts = _manifest_problems(manifest.manifest_path(old, configuration), hashing)
    return [Finding(PROBLEM, text, forceable=True) for text in texts]


def _manifest_problems(path, hashing):
    try:
        commands = list(manifest.compile_commands(path))
    except manifest.NoManifest:
        return ["%s does not exist. Build OLD first." % path]
    if not commands:
        return [manifest.nothing_to_restore("OLD")]
    if hashing and any(flags_mod.HASHING_FLAG not in c for c in commands):
        return ["OLD was built without %s. Every changed file time would look like a change." % flags_mod.HASHING_FLAG]
    return []


def _volumes(old, new):
    if not os.path.isdir(old) or _device(old) == _device(new):
        return []
    return [Finding(WARNING, "the two folders are on different volumes. The clone will use disk space.")]


def _device(folder):
    """The volume of FOLDER. If it does not exist yet, this is the volume of the nearest folder above it."""
    while not os.path.exists(folder):
        folder = os.path.dirname(folder)
    return os.stat(folder).st_dev
