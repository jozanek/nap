"""Trim all worktrees of a repository that nobody uses now (`nap trim-idle`).

A worktree is in use as long as cargo or rustc writes files in its build folder.

- No such file for `idle` seconds: trim, but keep the incremental data. The next
  build is as fast as before.
- No such file for `full_after` seconds: delete the incremental data too.

We leave out these worktrees:
- a donor: the one that the user names, and each one where `nap build` ran. A new
  worktree needs its incremental data, and `nap build` has compressed it already.
- a worktree where cargo or nap runs. We do not wait for it.
- a worktree that has no build of its own yet. It shares its files with the donor.
  So a trim frees almost nothing, and a full one makes the first build slow.
- a worktree whose `target` is a symlink. It can be the build of the donor.
"""
import json
import os
import shutil
import time
from typing import NamedTuple

from .. import worktree
from . import build, project, trim

FILE = "nap-idle.json"  # in `target`: the last build that we saw, and what we did. The next run skips such a worktree.
KEEP, FULL = "keep", "full"
# `trim` writes the compressed copy of a file before it deletes the file, and it works on many files at a time.
# With less free space than this, we first delete the incremental data. So the trim works on a full disk too.
MIN_FREE = 2**30


class Result(NamedTuple):
    root: str
    text: str  # what we did, or why we did nothing
    freed: int = 0  # bytes
    failed: bool = False  # also if only some files failed


def trim_idle(donor, idle, full_after, dry_run=False, log=print):
    """Trim the idle worktrees of the repository of DONOR. Yield one Result for each worktree, also for a skipped one."""
    roots = worktree.folders(donor)
    # The disk ignores upper and lower case, so two different paths can name the donor. We look for it before
    # the first trim: later, another session can remove a worktree, and then `samefile` is an error.
    donors = [root for root in roots if os.path.samefile(root, donor)]
    if not donors:
        raise project.CargoError("%s is not the root folder of a git worktree." % donor)
    for root in roots:
        target = os.path.join(root, project.TARGET)
        if root in donors:
            yield Result(root, "skipped, it is the donor")
        elif not project.is_project(root) or not project.profiles(target):
            yield Result(root, "skipped, it has no cargo build")
        elif os.path.islink(target):
            yield Result(root, "skipped, its folder %s is a symlink" % project.TARGET)
        else:
            try:
                with project.locked(project.cargo_locks(target), exclusive=True, log=log, wait=False):
                    result = _trim_one(root, target, idle, full_after, dry_run)
            except project.Busy:
                result = Result(root, "skipped, cargo or nap runs there")
            except OSError as e:
                result = Result(root, "the trim failed: %s" % e, failed=True)
            yield result


def last_build(target):
    """The time when cargo or rustc wrote the newest file in TARGET. None if all files come from the donor."""
    times = [
        os.lstat(path).st_mtime
        for profile in project.profiles(target)
        for path in trim.cargo_files(profile)
        if os.path.basename(path) not in project.CARGO_LOCKS  # nap can make these files too
    ]
    newest = max(times, default=0)
    return newest if newest > project.birth(target) else None


def _trim_one(root, target, idle, full_after, dry_run):
    """Trim TARGET, the build folder of ROOT, if it is idle. We have the lock, so no build runs. Return the Result."""
    if build.ran_in(target):
        return Result(root, "skipped, `nap build` ran there, so it is a donor too")
    built = last_build(target)
    if built is None:
        return Result(root, "skipped, it has no build of its own yet")
    age = time.time() - built
    if age < idle:
        return Result(root, "skipped, the last build was %d minutes ago" % (age // 60))
    level = FULL if age >= full_after or shutil.disk_usage(target).free < MIN_FREE else KEEP
    if _load(target) in ([built, level], [built, FULL]):
        return Result(root, "skipped, it is trimmed already")
    savings, problem = trim.trim_locked(target, level == KEEP, dry_run)
    freed = trim.freed(savings)
    data = "stays" if level == KEEP else "would be deleted" if dry_run else "is deleted"
    text = "%s, the incremental data %s" % (trim.freed_text(freed, dry_run), data)
    if problem:
        # We do not save this as done. So the next run tries the other files again.
        return Result(root, "%s. %s" % (text, problem), freed, failed=True)
    if not dry_run:
        # The newest file can be in the incremental data, which a full trim deletes. So look for it again.
        _save(target, [last_build(target), level])
    return Result(root, text, freed)


def _load(target):
    try:
        with open(os.path.join(target, FILE), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _save(target, state):
    with open(os.path.join(target, FILE), "w", encoding="utf-8") as f:
        json.dump(state, f)
