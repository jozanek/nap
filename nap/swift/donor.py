"""Judge a Swift package as a donor (OLD), and the folder that gets its build (NEW)."""
import os

from ..donor import SLOW, WRONG, Finding, Verdict, build_problem, same_folder, volumes
from . import compiled, flags as flags_mod, manifest, relocate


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


def _old_build(old):
    build = os.path.join(old, ".build")
    problem = build_problem(build, "OLD")
    if not problem and not os.path.isdir(build):
        problem = "There is no build folder %s. Build OLD with `nap build %s`." % (build, old)
    return [Finding(WRONG, problem)] if problem else []


def _new_folder(new):
    build = os.path.join(new, ".build")
    problem = build_problem(build, "NEW")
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
