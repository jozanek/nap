"""Tell how good a donor build is for a worktree (read-only)."""
import os
import subprocess

from . import flags as flags_mod, manifest, relocate
from .restore import check_old_build


def _git(folder, *args):
    r = subprocess.run(["git", "-C", folder] + list(args), capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def status(old, new):
    """Return a list of lines about OLD as a donor for NEW."""
    old, new = os.path.realpath(old), os.path.realpath(new)
    configuration = flags_mod.saved_configuration(old)
    lines = []
    problem = relocate.root_problem(old, new)
    if problem:
        lines.append("PROBLEM: " + problem)
    else:
        lines.append("ok: the root paths have the same length (%d bytes)" % len(os.fsencode(old)))
    for role, folder in (("OLD", old), ("NEW", new)):
        if role == "NEW" and new == old:
            continue  # the same folder: say it once
        problem = relocate.build_problem(os.path.join(folder, ".build"), role)
        if problem:
            lines.append("PROBLEM: " + problem)
    if os.path.exists(os.path.join(new, ".build")):
        lines.append("note: NEW has a .build folder. `restore` needs NEW without one.")
    for p in check_old_build(old, configuration):
        lines.append("PROBLEM: " + p)
    if flags_mod.load(old) is None:
        lines.append("note: OLD has no saved flags. Build it with `nap build`, or give flags to `restore`.")
    if os.path.exists(manifest.manifest_path(old, configuration)):
        lines.append("ok: OLD has a build manifest")
    head_old, head_new = _git(old, "rev-parse", "HEAD"), _git(new, "rev-parse", "HEAD")
    if head_old and head_new:
        if head_old == head_new:
            lines.append("ok: both worktrees are at the same commit")
        else:
            stat = _git(new, "diff", "--shortstat", head_old, head_new) or "no difference in files"
            lines.append("commits differ: %s" % stat)
            lines.append(
                "note: the saving depends on how far the change spreads, not on the file count. "
                "A change to a type that many files use makes most files compile again."
            )
    for name, folder in (("OLD", old), ("NEW", new)):
        dirty = _git(folder, "status", "--porcelain", "--untracked-files=no")
        if dirty:
            lines.append("note: %s has %d uncommitted changes" % (name, len(dirty.splitlines())))
    return lines
