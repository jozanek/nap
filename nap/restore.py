"""Restore a SwiftPM build folder from another worktree.

Steps:
1. Clone OLD/.build to NEW/.build (APFS copy-on-write, no disk space).
2. Replace the old root path by the new root path inside the clone.
3. Toolchains without file hashing (before Swift 6.3) only: copy the file time
   of every unchanged source file from OLD to NEW (`filetimes.sync`).
4. Let SwiftPM plan the build in NEW (it compiles nothing). This writes the
   manifest with the real command lines of NEW.
5. Fix the arguments hash in every module's build record (`fix_hashes`).

Then a normal `swift build` with the same flags compiles only what changed.
"""
import os
import shutil
import subprocess

from . import argshash, filetimes, flags as flags_mod, manifest, relocate, swift
from .flags import HASHING_FLAG
from .options import Table


class RestoreError(Exception):
    pass


def _run(argv, what):
    """Run a command and drop its output. Its error text goes to the terminal.

    If the command fails, raise a RestoreError that names the step WHAT.
    """
    try:
        subprocess.run(argv, check=True, stdout=subprocess.DEVNULL)
    except subprocess.CalledProcessError as e:
        raise RestoreError("%s failed (exit code %d)" % (what, e.returncode)) from None


def _remove_clone(clone, log):
    """Remove the clone of a failed restore. If a part stays, warn and name the folder.

    The first call removes all that it can, and it ignores errors. If the clone is
    still there, a second call fails at the first error that is left, and we report
    that error. A folder that stays makes the next restore stop with ".build exists already".

    The clone can be a symlink, if one appeared after our checks. `rmtree` refuses
    a symlink, so we remove the link. `cp` can have written a copy of the build into
    the folder behind it. That folder is not ours, so we leave it and name the copy.
    """
    shutil.rmtree(clone, ignore_errors=True)
    if not os.path.lexists(clone):
        return
    try:
        if os.path.islink(clone):
            copy = os.path.join(os.path.realpath(clone), ".build")
            os.unlink(clone)
            log("warning: %s was a symlink. We removed the link, but a copy of the build can be in %s." % (clone, copy))
        else:
            shutil.rmtree(clone)
    except OSError as e:
        log("warning: could not remove %s: %s. Remove it before you try again." % (clone, e))


def _package_names(root, configuration):
    """The `-package-name` of each module in the manifest of ROOT. Empty if ROOT has no manifest."""
    try:
        commands = list(manifest.compile_commands(manifest.manifest_path(root, configuration)))
    except manifest.NoManifest:
        return {}
    return {manifest.module_name(argv[1:]): argshash.package_name(argv[1:]) for argv in commands}


def _root_package_names(root, configuration):
    """The `-package-name` of the root package in the manifest of ROOT, as a set. Empty if we cannot tell."""
    commands = manifest.root_compile_commands(manifest.manifest_path(root, configuration))
    return {argshash.package_name(argv[1:]) for argv in commands} - {None}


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

    Returns a list of (module, status). Status is one of "patched",
    "already right", "command line changed", "no build record", "unknown option".
    """
    table = table or Table()
    old_packages = _package_names(old, configuration)
    root_names = _root_package_names(new, configuration)
    result = []
    for argv in manifest.compile_commands(manifest.manifest_path(new, configuration)):
        swiftc, args = argv[0], argv[1:]
        module = manifest.module_name(args)
        priors = manifest.priors_path(args)
        if priors is None or not os.path.exists(priors):
            result.append((module, "no build record"))
            continue
        driver = argshash.swift_driver_path(swiftc)
        try:
            mine = argshash.compute_hash(table, args, driver)
            package = old_packages.get(module) if argshash.package_name(args) in root_names else None
            moved = argshash.move_args(args, new, old, package)
            theirs = argshash.compute_hash(table, moved, driver)
        except argshash.ParseError:
            result.append((module, "unknown option"))
            continue
        with open(priors, "rb") as f:
            data = f.read()
        if data.count(mine.encode()) == 1:
            result.append((module, "already right"))
        elif data.count(theirs.encode()) != 1:
            result.append((module, "command line changed"))
        else:
            if not dry_run:
                st = os.stat(priors)
                with open(priors, "wb") as f:
                    f.write(data.replace(theirs.encode(), mine.encode()))
                os.utime(priors, ns=(st.st_atime_ns, st.st_mtime_ns))
            result.append((module, "patched"))
    return result


def check_old_build(old, configuration="debug", hashing=None):
    """Return the problems that make OLD a bad source for a restore.

    `hashing`: does the toolchain know the file hashing flag? (None: ask the toolchain.)
    """
    use_hashing = swift.supports_hashing() if hashing is None else hashing
    path = manifest.manifest_path(old, configuration)
    try:
        commands = list(manifest.compile_commands(path))
    except manifest.NoManifest:
        return ["%s does not exist. Build OLD first." % path]
    problems = []
    if not commands:
        problems.append("no Swift compile commands in the manifest")
    if use_hashing and any(HASHING_FLAG not in c for c in commands):
        problems.append(
            "OLD was built without %s. Every changed file time would look like a change." % HASHING_FLAG
        )
    return problems


def restore(old, new, raw_flags=None, build_tests=None, force=False, configuration="debug", log=print, hashing=None):
    """Restore NEW/.build from OLD/.build.

    `raw_flags` are the `swift build` flags of the old build. If they are None,
    the flags that `nap build` saved in OLD are used.

    `build_tests`: did the old build build the test targets? None uses the
    choice saved in OLD; with flags given by the caller, None means True.

    `hashing`: does the toolchain know the file hashing flag? (None: ask the
    toolchain.) With the flag, the driver compares file contents. Without it,
    we copy the file times of unchanged files from OLD to NEW.

    `log` gets one line at a time. A warning starts with "warning:". The command
    line sends these lines to stderr.
    """
    old, new = os.path.realpath(old), os.path.realpath(new)
    # Check the links before the flags. Behind a bad link, the flags are missing, and the error would blame that.
    for role, root in (("OLD", old), ("NEW", new)):
        problem = relocate.build_problem(os.path.join(root, ".build"), role)
        if problem:
            raise RestoreError(problem)
    use_hashing = swift.supports_hashing() if hashing is None else hashing
    saved_tests = True
    if raw_flags:
        # The donor has the hashing flag (we check it below), so NEW must have it too.
        args = flags_mod.split_flags(raw_flags)
        if use_hashing:
            args = flags_mod.ensure_hashing(args)
    else:
        saved = flags_mod.load(old)
        if saved is None:
            raise RestoreError(
                "%s has no saved flags. Build it with `nap build %s`, or give the flags after `--`."
                % (old, old)
            )
        saved_tests, args = saved
    if build_tests is None:
        build_tests = saved_tests
    if old == new:
        raise RestoreError("OLD and NEW are the same folder")
    problem = relocate.root_problem(old, new)
    if problem:
        raise RestoreError(problem)
    if not os.path.isdir(os.path.join(old, ".build")):
        raise RestoreError("%s/.build does not exist" % old)
    if not os.path.isdir(new):
        raise RestoreError("%s is not a folder" % new)
    if os.path.exists(os.path.join(new, ".build")):
        raise RestoreError("%s/.build exists already" % new)
    problems = check_old_build(old, configuration, use_hashing)
    if problems and not force:
        raise RestoreError("\n".join(problems) + "\nUse --force to go on.")
    for p in problems:
        log("warning: " + p)
    if os.stat(old).st_dev != os.stat(new).st_dev:
        log("warning: the two folders are on different volumes. The clone will use disk space.")

    clone = os.path.join(new, ".build")
    try:
        log("1. clone .build")
        _run(["cp", "-cpR", os.path.join(old, ".build"), clone], "copying %s/.build" % old)
        # A symlink can appear after our first check. `relocate` refuses it too, but with a ValueError.
        problem = relocate.build_problem(clone, "NEW")
        if problem:
            raise RestoreError(problem)
        log("2. replace the root path")
        stats = relocate.relocate(clone, old, new)
        log("   %(patched)d of %(files)d files patched" % stats)
        if not use_hashing:
            log("3. copy the file times of unchanged source files (this swift-driver has no file hashing)")
            times = filetimes.sync(old, new)
            log("   %(copied)d copied, %(different)d changed, %(missing)d only in the donor" % times)
        else:
            log("3. file times: nothing to do, the driver compares file contents")
        log("4. plan the build")
        _run(
            ["swift", "build", "--package-path", new, "--print-manifest-job-graph"]
            + (["--build-tests"] if build_tests else [])
            + args,
            "planning the build in %s" % new,
        )
        log("5. fix the arguments hashes")
        result = fix_hashes(old, new, configuration=configuration)
        flags_mod.save(new, build_tests, args)
    except BaseException:
        _remove_clone(clone, log)
        raise
    for module, status in result:
        log("   %-28s %s" % (module, status))
    # If the donor has no saved flags and every module matched, the flags that
    # we got are proven to be the flags of the donor build. Save them there too.
    if raw_flags and flags_mod.load(old) is None and result and all(s == "patched" for _, s in result):
        flags_mod.save(old, build_tests, args)
        log("   the flags are right: saved them in %s too" % old)
    return result
