"""Tell how good a donor build is for a worktree (read-only)."""
import os
import subprocess

from . import donor
from .cargo import project as cargo_project, restore as cargo_restore
from .swift import donor as swift_donor


def _git(folder, *args):
    r = subprocess.run(["git", "-C", folder] + list(args), capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def status(toolchain, old, new):
    """Return a list of lines about OLD as a donor for NEW.

    A line starts with "PROBLEM:" exactly when `nap restore OLD NEW` would stop because of it.
    """
    old, new = os.path.realpath(old), os.path.realpath(new)
    cargo = cargo_project.is_project(old)
    if cargo:
        verdict = cargo_restore.check(old, new)
    else:
        verdict = swift_donor.check(old, new, hashing=toolchain.supports_hashing())
    lines = [("warning: " if f.effect == donor.NOTE else "PROBLEM: ") + f.text for f in verdict.findings]
    if verdict.error() is None:
        lines.append("ok: `nap restore` can use this donor")
    head_old, head_new = _git(old, "rev-parse", "HEAD"), _git(new, "rev-parse", "HEAD")
    if head_old and head_new:
        if head_old == head_new:
            lines.append("ok: both worktrees are at the same commit")
        else:
            stat = _git(new, "diff", "--shortstat", head_old, head_new) or "no difference in files"
            lines.append("commits differ: %s" % stat)
            if not cargo:
                lines.append(
                    "note: the saving depends on how far the change spreads, not on the file count. "
                    "A change to a type that many files use makes most files compile again."
                )
    for name, folder in (("OLD", old), ("NEW", new)):
        dirty = _git(folder, "status", "--porcelain", "--untracked-files=no")
        if dirty:
            lines.append("note: %s has %d uncommitted changes" % (name, len(dirty.splitlines())))
    return lines
