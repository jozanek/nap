"""Restore a SwiftPM build folder from another worktree.

Steps:
1. Clone OLD/.build to a private folder in NEW (APFS copy-on-write, no disk space).
2. Replace the old root path by the new root path inside the clone. Then move
   the clone to NEW/.build.
3. Toolchains without file hashing (before Swift 6.3) only: copy the file time
   of every unchanged source file from OLD to NEW (`filetimes.sync`).
4. Let SwiftPM plan the build in NEW (it compiles nothing). This writes the
   manifest with the real command lines of NEW.
5. Fix the arguments hash in every module's build record (`fix_hashes` in `compiled.py`).

Then a normal `swift build` with the same flags compiles only what changed.
"""
import contextlib
import os
import shutil
import subprocess
import tempfile

from . import donor, filetimes, flags as flags_mod, relocate, swift
from .compiled import PATCHED, fix_hashes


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


@contextlib.contextmanager
def private_folder(new, prefix, log):
    """Make a folder in NEW for a clone that is not ready. At the end, remove it and what is still in it."""
    folder = tempfile.mkdtemp(prefix=prefix, dir=new)
    try:
        # After a kill, this folder stays. git must not show it, or somebody commits a whole build.
        with open(os.path.join(folder, ".gitignore"), "w", encoding="utf-8") as f:
            f.write("*\n")
        yield folder
    finally:
        _remove(folder, log)


def _clone(old, new, settings, log):
    """Make NEW/.build: a clone of OLD/.build with the root path of NEW and the flags in SETTINGS.

    A build in a clone that still has the paths of OLD fails. So we work in a private
    folder, and `.build` appears only when the clone is ready. If a kill stops the
    restore, NEW has no `.build`, or one that a build can use. Such a build compiles
    too much, but its result is right.

    A `.build` that appears after `donor.check` is safe. The rename fails if it is a
    symlink or a folder with files, and changes nothing there.
    """
    with private_folder(new, ".build-nap-", log) as private:
        clone = os.path.join(private, ".build")
        log("1. clone .build")
        _run(["cp", "-cpR", os.path.join(old, ".build"), clone], "copying %s/.build" % old)
        log("2. replace the root path")
        stats = relocate.relocate(clone, old, new)
        log("   %(patched)d of %(files)d files patched" % stats)
        flags_mod.save(private, settings)
        os.rename(clone, os.path.join(new, ".build"))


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
    if saved is None and result and all(s == PATCHED for _, s in result):
        flags_mod.save(old, settings)
        log("   the flags are right: saved them in %s too" % old)
    return result
