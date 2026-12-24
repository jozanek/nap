"""Restore a SwiftPM build folder from another worktree.

Steps:
1. Clone OLD/.build to a private folder in NEW (APFS copy-on-write, no disk space).
2. Replace the old root path by the new root path inside the clone. Then move
   the clone to NEW/.build.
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
import tempfile

from . import argshash, donor, filetimes, flags as flags_mod, manifest, relocate, swift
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


def _remove(folder, log):
    """Remove FOLDER, which this restore made. If a part stays, warn and name the folder.

    The first call removes all that it can, and it ignores errors. If the folder is
    still there, a second call fails at the first error that is left, and we report
    that error. A `.build` that stays makes the next restore stop with ".build exists already".
    """
    shutil.rmtree(folder, ignore_errors=True)
    if not os.path.lexists(folder):
        return
    try:
        shutil.rmtree(folder)
    except OSError as e:
        log("warning: could not remove %s: %s. Remove it before you try again." % (folder, e))


def _clone(old, new, settings, log):
    """Make NEW/.build: a clone of OLD/.build with the root path of NEW and the flags in SETTINGS.

    A build in a clone that still has the paths of OLD fails. So we work in a private
    folder, and `.build` appears only when the clone is ready. If a kill stops the
    restore, NEW has no `.build`, or one that a build can use. Such a build compiles
    too much, but its result is right.

    A `.build` that appears after `donor.check` is safe. The rename fails if it is a
    symlink or a folder with files, and changes nothing there.
    """
    private = tempfile.mkdtemp(prefix=".build-nap-", dir=new)
    clone = os.path.join(private, ".build")
    try:
        # After a kill, this folder stays. git must not show it, or somebody commits a whole build.
        with open(os.path.join(private, ".gitignore"), "w", encoding="utf-8") as f:
            f.write("*\n")
        log("1. clone .build")
        _run(["cp", "-cpR", os.path.join(old, ".build"), clone], "copying %s/.build" % old)
        log("2. replace the root path")
        stats = relocate.relocate(clone, old, new)
        log("   %(patched)d of %(files)d files patched" % stats)
        flags_mod.save(private, settings)
        os.rename(clone, os.path.join(new, ".build"))
    finally:
        _remove(private, log)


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


def restore(old, new, raw_flags=None, build_tests=None, force=False, log=print, hashing=None):
    """Restore NEW/.build from OLD/.build.

    `raw_flags` are the `swift build` flags of the old build. If they are None,
    the flags that `nap build` saved in OLD are used.

    `build_tests`: did the old build build the test targets? `flags.decide`
    joins it with the choice saved in OLD.

    `hashing`: does the toolchain know the file hashing flag? (None: ask the
    toolchain.) With the flag, the driver compares file contents. Without it,
    we copy the file times of unchanged files from OLD to NEW.

    `log` gets one line at a time. A warning starts with "warning:". The command
    line sends these lines to stderr.
    """
    old, new = os.path.realpath(old), os.path.realpath(new)
    use_hashing = swift.supports_hashing() if hashing is None else hashing
    verdict = donor.check(old, new, hashing=use_hashing, given=raw_flags)
    error = verdict.error(force)
    if error:
        raise RestoreError(error)
    for text in verdict.warnings(force):
        log("warning: " + text)
    saved = flags_mod.load(old)
    # The donor has the hashing flag (`donor.check` looks for it), so NEW must have it too.
    settings = flags_mod.decide(saved, raw_flags, build_tests, hashing=use_hashing)

    _clone(old, new, settings, log)
    try:
        if not use_hashing:
            log("3. copy the file times of unchanged source files (this swift-driver has no file hashing)")
            times = filetimes.sync(old, new)
            log("   %(copied)d copied, %(different)d changed, %(missing)d only in the donor" % times)
        else:
            log("3. file times: nothing to do, the driver compares file contents")
        log("4. plan the build")
        _run(
            swift.build_command(new, ["--print-manifest-job-graph"] + settings.flags, settings.build_tests),
            "planning the build in %s" % new,
        )
        log("5. fix the arguments hashes")
        result = fix_hashes(old, new, configuration=settings.configuration)
    except BaseException:
        _remove(os.path.join(new, ".build"), log)
        raise
    for module, status in result:
        log("   %-28s %s" % (module, status))
    # If the donor has no saved flags and every module matched, the flags that
    # we got are proven to be the flags of the donor build. Save them there too.
    if saved is None and result and all(s == "patched" for _, s in result):
        flags_mod.save(old, settings)
        log("   the flags are right: saved them in %s too" % old)
    return result
