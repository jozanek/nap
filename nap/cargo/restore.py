"""Restore a cargo build folder from another worktree.

Steps:
1. Clone OLD/target to a private folder in NEW (APFS copy-on-write, no disk space).
   Only the folders that cargo builds in, not the finished programs.
2. Delete the units of the repository's own packages in the clone. They can hold the
   path of OLD, and their sources can differ. cargo compiles them again, and rustc
   uses the incremental data of OLD if both builds use nap's rustc wrapper.
3. Move the clone to NEW/target.

Then a normal cargo command in NEW compiles only the repository's own packages.
"""
import os
import subprocess

from .. import donor, relocate
from ..restore import RestoreError, private_folder
from . import apfs, build, project

# `deps` and `.fingerprint` are there only before Rust 1.100.
FOLDERS = ("build", "deps", ".fingerprint", "incremental")


def check(old, new, *, new_exists=True):
    """Return the donor.Verdict on a restore from OLD to NEW. This changes nothing.

    `new_exists`: False if NEW is only a plan (`nap new`). Then NEW itself is not checked.
    """
    old, new = os.path.realpath(old), os.path.realpath(new)
    if old == new:
        return donor.Verdict([donor.same_folder(old)])
    old_problem, new_problem = _old_problem(old), _new_problem(new) if new_exists else None
    findings = [donor.Finding(donor.WRONG, text) for text in (old_problem, new_problem) if text]
    slow = None if old_problem else _wrapper_problem(old, new)
    if slow:
        findings.append(donor.Finding(donor.NOTE, slow))
    return donor.Verdict(findings + donor.volumes(old, new))


def _old_problem(old):
    target = os.path.join(old, project.TARGET)
    problem = relocate.build_problem(target, "OLD")
    if problem:
        return problem
    vendor = project.vendor_folder(old)
    if vendor:
        # cargo looks at the file times there. A new worktree has new times, and in an old one a change can look old.
        return "OLD has its dependencies in %s. nap can not restore such a project. Build NEW with cargo." % vendor
    if not project.profiles(target):
        return "There is no cargo build in %s. Build OLD, for example with `nap build %s -- test --no-run`." % (
            target, old)
    if not project.own_packages(old):
        return "%s has no Cargo.lock with its own packages. Build OLD again with `nap build %s`." % (old, old)
    return None


def _new_problem(new):
    target = os.path.join(new, project.TARGET)
    problem = relocate.build_problem(target, "NEW")
    if problem:
        return problem
    if not os.path.isdir(new):
        return "%s is not a folder. Make the worktree first." % new
    if os.path.exists(target):
        return "%s exists already. Build in it with cargo, or remove the folder and restore again." % target
    return None


def _wrapper_problem(old, new):
    """Say why rustc can not use the incremental data of OLD in NEW, or return None."""
    result = "The first build in NEW compiles your own packages in full. "
    if not project.uses_our_wrapper(new):
        config = os.path.join(os.path.commonpath([old, new]), ".cargo", "config.toml")
        return result + (
            "It would be faster with nap's rustc wrapper. Put these lines in %s and run `nap build %s`:\n"
            "[build]\nrustc-wrapper = \"%s\"" % (config, old, project.WRAPPER))
    if not build.load(old).wrapper:
        return result + "`nap build %s` prevents this for the next worktree." % old
    return None


def restore(old, new, force=False, log=print):
    """Restore NEW/target from OLD/target."""
    old, new = os.path.realpath(old), os.path.realpath(new)
    verdict = check(old, new)
    error = verdict.error(force)
    if error:
        raise RestoreError(error)
    for text in verdict.warnings(force):
        log("warning: " + text)
    target = os.path.join(new, project.TARGET)
    # A clone that still has the units of OLD gives wrong results. So `target` appears only when it is ready.
    with private_folder(new, ".target-nap-", log) as private:
        clone = os.path.join(private, project.TARGET)
        log("1. clone %s" % project.TARGET)
        _clone(old, clone, log)
        packages = project.own_packages(old, new)
        log("2. leave out your own packages: %s" % ", ".join(sorted(packages)))
        project.delete_units(clone, packages)
        if os.path.lexists(target):
            raise RestoreError("another program made %s during the restore. Remove it and restore again." % target)
        os.rename(clone, target)


def _clone(old, clone, log):
    """Clone the build of OLD to the new folder CLONE. Wait until no other command writes in OLD."""
    target = os.path.join(old, project.TARGET)
    with project.locked([old] + project.cargo_locks(target), exclusive=False, log=log):
        # `idle.last_build` needs this order: the folder is newer than all files that OLD has now.
        os.mkdir(clone)
        apfs.copy_marks(target, clone)
        for profile in project.profiles(target):
            folder = os.path.join(clone, os.path.relpath(profile, target))
            os.makedirs(folder)
            _copy(profile, FOLDERS + (".cargo-lock",), folder)
        _copy(target, (".rustc_info.json", "CACHEDIR.TAG", build.FILE), clone)


def _copy(source, names, folder):
    """Clone those of NAMES that exist in the folder SOURCE into FOLDER."""
    paths = [path for path in (os.path.join(source, name) for name in names) if os.path.exists(path)]
    if paths:
        r = subprocess.run(["cp", "-cpR"] + paths + [folder], stdout=subprocess.DEVNULL)
        if r.returncode != 0:
            raise RestoreError("copying %s failed (exit code %d)" % (source, r.returncode))
