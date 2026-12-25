"""Trim all worktrees of a repository that nobody uses now (`nap trim-idle`).

A worktree is in use as long as cargo or rustc writes files in its build folder.

- No such file for `idle` seconds: trim, but keep the incremental data. The next
  build is as fast as before.
- No such file for `full_after` seconds: delete the incremental data too.

We leave out these worktrees:
- the donor. A new worktree needs its incremental data, and `nap build` has
  compressed it already.
- a worktree where cargo or nap runs. We do not wait for it.
- a worktree that has no build of its own yet. It shares its files with the donor.
  So a trim frees almost nothing, and a full one makes the first build slow.
"""
import json
import os
import shutil
import time
from typing import NamedTuple

from .. import worktree
from . import project, trim

FILE = "nap-idle.json"  # in `target`: the last build that we saw, and what we did. The next run skips such a worktree.
KEEP, FULL = "keep", "full"
# `trim` writes the compressed copy of a file before it deletes the file, and it works on many files at a time.
# With less free space than this, we first delete the incremental data. So the trim works on a full disk too.
MIN_FREE = 2**30


class Result(NamedTuple):
    root: str
    text: str  # what we did, or why we did nothing
    freed: int = 0  # bytes
    failed: bool = False


def trim_idle(donor, idle, full_after, dry_run=False, log=print):
    """Trim the idle worktrees of the repository of DONOR. Yield one Result for each worktree, also for a skipped one."""
    roots = worktree.folders(donor)
    # The disk ignores upper and lower case, so two different paths can name the donor.
    if not any(os.path.samefile(root, donor) for root in roots):
        raise project.CargoError("%s is not the root folder of a git worktree." % donor)
    for root in roots:
        target = os.path.join(root, project.TARGET)
        if os.path.samefile(root, donor):
            yield Result(root, "skipped, it is the donor")
        elif not project.is_project(root) or not project.profiles(target):
            yield Result(root, "skipped, it has no cargo build")
        else:
            try:
                with project.locked(project.cargo_locks(target), exclusive=True, log=log, wait=False):
                    text, freed = _trim_one(target, idle, full_after, dry_run, log)
                result = Result(root, text, freed)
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
    # `restore` makes the folder, and its files keep the times that they have in the donor.
    return newest if newest > os.stat(target).st_birthtime else None


def _trim_one(target, idle, full_after, dry_run, log):
    """Trim TARGET if it is idle. We have the lock, so no build runs. Return the text and the freed bytes."""
    built = last_build(target)
    if built is None:
        return "skipped, it has no build of its own yet", 0
    age = time.time() - built
    if age < idle:
        return "skipped, the last build was %d minutes ago" % (age // 60), 0
    level = FULL if age >= full_after or shutil.disk_usage(target).free < MIN_FREE else KEEP
    if _load(target) in ([built, level], [built, FULL]):
        return "skipped, it is trimmed already", 0
    savings = trim.trim_locked(target, level == KEEP, dry_run, log)
    if not dry_run:
        # The newest file can be in the incremental data, which a full trim deletes. So look for it again.
        _save(target, [last_build(target), level])
    freed = trim.freed(savings)
    text = "at least %.1f MiB would be freed" if dry_run else "%.1f MiB freed"
    return (text + (", the incremental data stays" if level == KEEP else "")) % (freed / 2**20), freed


def _load(target):
    try:
        with open(os.path.join(target, FILE), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _save(target, state):
    with open(os.path.join(target, FILE), "w", encoding="utf-8") as f:
        json.dump(state, f)
