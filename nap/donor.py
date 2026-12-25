"""Judge a donor (OLD) and the folder that gets its build (NEW).

`check` is for Swift packages. A cargo project has its own check in `cargo/restore.py`,
with the same Verdict.

`restore`, `new` and `status` all use `check`, so they find the same problems in
the same order. Each command decides only what to do with the verdict: `restore`
stops, `new` stops before it changes git, and `status` prints it.
"""
import os
from typing import List, NamedTuple

from . import compiled, flags as flags_mod, manifest, relocate

# What a finding does to a restore.
WRONG = "wrong"  # it can not work, or it would change the wrong folder: always stop
SLOW = "slow"  # its result is right, but the next build compiles too much: stop, or go on with --force
NOTE = "note"  # it works: go on with a warning


class Finding(NamedTuple):
    effect: str
    # A WRONG or SLOW text ends with the next step. The skill tells an agent to follow it.
    text: str


class Verdict(NamedTuple):
    """The findings of `check`, in the order of the checks."""

    findings: List[Finding]

    def error(self, force=False):
        """The text to stop with, or None. FORCE skips the SLOW findings."""
        stop = [f for f in self.findings if f.effect == WRONG or (f.effect == SLOW and not force)]
        if not stop:
            return None
        text = "\n".join(f.text for f in stop)
        return text + "\nUse --force to go on." if all(f.effect == SLOW for f in stop) else text

    def warnings(self, force=False):
        """The texts to warn with. With FORCE, this includes the SLOW findings."""
        return [f.text for f in self.findings if f.effect == NOTE or (f.effect == SLOW and force)]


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
        return Verdict([same_folder(old)])
    findings = []
    build_findings = _old_build(old)
    findings += build_findings
    if new_exists:
        findings += _new_folder(new)
    problem = relocate.root_problem(old, new)
    if problem:
        findings.append(Finding(WRONG, problem))
    if not build_findings:
        saved = flags_mod.load(old)
        if saved is None and not given:
            findings.append(Finding(
                WRONG,
                "%s has no saved flags. Build it with `nap build %s`, or give the flags to `nap restore` after `--`."
                % (old, old),
            ))
        findings += _manifest(old, flags_mod.decide(saved, given, hashing=hashing).configuration, hashing)
    findings += volumes(old, new)
    return Verdict(findings)


def same_folder(folder):
    return Finding(WRONG, "OLD and NEW are the same folder: %s. Give another folder as NEW." % folder)


def _old_build(old):
    build = os.path.join(old, ".build")
    problem = relocate.build_problem(build, "OLD")
    if not problem and not os.path.isdir(build):
        problem = "There is no build folder %s. Build OLD with `nap build %s`." % (build, old)
    return [Finding(WRONG, problem)] if problem else []


def _new_folder(new):
    build = os.path.join(new, ".build")
    problem = relocate.build_problem(build, "NEW")
    if not problem and not os.path.isdir(new):
        problem = "%s is not a folder. Make the worktree first." % new
    if not problem and os.path.exists(build):
        problem = "%s exists already. A restore needs NEW without it. Build NEW with `nap build %s`." % (build, new)
    return [Finding(WRONG, problem)] if problem else []


def _manifest(old, configuration, hashing):
    """The problems of the build in OLD. A restore from it is slow, but not wrong."""
    problem = _manifest_problem(old, configuration, hashing)
    return [Finding(SLOW, problem)] if problem else []


def _manifest_problem(old, configuration, hashing):
    try:
        modules = compiled.load(old, configuration)
    except manifest.NoManifest as e:
        return "%s does not exist. Build OLD with `nap build %s`." % (e.path, old)
    if not modules:
        return manifest.nothing_to_restore(old)
    if hashing and not all(module.has_option(flags_mod.HASHING_FLAG) for module in modules):
        return (
            "OLD was built without %s. Every changed file time would look like a change. "
            "Build OLD again with `nap build %s`." % (flags_mod.HASHING_FLAG, old)
        )
    return None


def volumes(old, new):
    # `nap new` asks before NEW exists. `restore` asks again when git has made it.
    if not (os.path.isdir(old) and os.path.isdir(new)) or os.stat(old).st_dev == os.stat(new).st_dev:
        return []
    return [Finding(NOTE, "the two folders are on different volumes. The clone will use disk space.")]
