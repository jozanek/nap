"""Keep a donor worktree fresh, and make new worktrees from it.

`refresh`: move the donor to the latest commit of the main branch and build it.
The donor keeps its path, so this is a normal incremental build.

`new`: make a git worktree for a branch, with a path that has the same length
as the donor path, and restore the donor's build into it. The new branch
starts at the commit of the donor, so only the branch's own changes will
compile.
"""
import hashlib
import os
import re
import subprocess

from . import flags as flags_mod, relocate, restore as restore_mod, swift

MIN_NAME = 8


class WorktreeError(Exception):
    pass


def git(folder, *args):
    r = subprocess.run(["git", "-C", folder] + list(args), capture_output=True, text=True)
    if r.returncode != 0:
        raise WorktreeError("git %s failed: %s" % (" ".join(args), (r.stderr or r.stdout).strip()))
    return r.stdout.strip()


def _no_dash(value, what):
    """Refuse a value that git could read as an option."""
    if value.startswith("-"):
        raise WorktreeError("%s %r starts with `-`. git would read it as an option." % (what, value))


def _check_branch(donor, branch):
    """Refuse a branch name that git does not allow (this includes names that start with `-`)."""
    _no_dash(branch, "the branch name")
    git(donor, "check-ref-format", "--branch", branch)


def _commit(donor, ref):
    """The commit that REF names in DONOR, as a full hash."""
    _no_dash(ref, "the base")
    try:
        return git(donor, "rev-parse", "--verify", "--quiet", ref + "^{commit}")
    except WorktreeError:
        raise WorktreeError("%s is not a commit in %s" % (ref, donor)) from None


def fit_name(branch, length):
    """A folder name for BRANCH that is exactly `length` characters long.

    The name starts with the branch name (with `/` and other odd characters
    replaced by `-`). If the branch name is too short, we add part of its hash.
    If it is too long, we cut it and add 6 characters of its hash.
    """
    if length < MIN_NAME:
        raise WorktreeError(
            "the new folder name needs at least %d characters, but there is room for only %d. "
            "Give the donor a longer folder name (for example `wt-donor`), "
            "or use a --parent that is %d characters shorter."
            % (MIN_NAME, max(length, 0), MIN_NAME - length)
        )
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", branch).strip("-.") or "wt"
    digest = hashlib.sha256(branch.encode("utf-8")).hexdigest()
    if len(slug) == length:
        return slug
    if len(slug) < length:
        name = slug + ("-" if length - len(slug) > 1 else "")
    else:
        name = slug[: length - 7].rstrip("-.") + "-"
        name += digest[:6]
    i = 0
    while len(name) < length:
        name += digest[i % len(digest)]
        i += 1
    return name


def _dirty(folder):
    return git(folder, "status", "--porcelain", "--untracked-files=no")


def refresh(donor, remote="origin", branch="main", log=print, build=True):
    """Move DONOR to the latest REMOTE/BRANCH and build it. Return the build's exit code."""
    donor = os.path.realpath(donor)
    _no_dash(remote, "the remote")
    _check_branch(donor, branch)
    if _dirty(donor):
        raise WorktreeError("%s has uncommitted changes. A donor must stay clean." % donor)
    log("fetch %s %s" % (remote, branch))
    git(donor, "fetch", "--", remote, branch)
    # A branch can be checked out in one worktree only, so the donor stays detached.
    git(donor, "checkout", "--detach", "%s/%s" % (remote, branch))
    log("donor is at %s" % git(donor, "log", "-1", "--format=%h %s"))
    if not build:
        return 0
    return swift.build(donor).returncode


def _undo(donor, path, branch, new_branch, log):
    """Remove the worktree that `new_worktree` made, and its branch if we made that too.

    If a step fails, warn and name what stays. The error of `git` holds the whole
    command, so it names the path or the branch. We delete the branch only after
    the worktree is removed. If the removal fails, git can forget the worktree and
    leave its folder. Then the user must delete the folder and the branch.
    """
    try:
        git(donor, "worktree", "remove", "--force", path)
    except WorktreeError as e:
        log("warning: could not remove the new worktree: %s" % e)
        if new_branch:
            log(
                "warning: the new branch %s stays. Before you run `nap new` again, "
                "delete the folder and run `git branch -D %s`." % (branch, branch)
            )
        return
    log("warning: the restore did not finish; removed the new worktree %s" % path)
    if new_branch:
        try:
            git(donor, "branch", "-D", branch)
        except WorktreeError as e:
            log("warning: could not delete the new branch: %s" % e)


def new_worktree(donor, branch, base=None, parent=None, force=False, log=print):
    """Make a worktree for BRANCH and restore the donor's build into it. Return its path."""
    donor = os.path.realpath(donor)
    parent = os.path.realpath(parent) if parent else os.path.dirname(donor)
    _check_branch(donor, branch)
    start = _commit(donor, base) if base else git(donor, "rev-parse", "HEAD")
    # --force does not skip this: `restore` refuses a symlink too, but only after we changed git.
    problem = relocate.build_problem(os.path.join(donor, ".build"), "OLD")
    if problem:
        raise WorktreeError(problem)
    saved = flags_mod.load(donor)
    if saved is None:
        raise WorktreeError(
            "%s has no saved flags. Build it with `nap build %s` first." % (donor, donor)
        )
    problems = restore_mod.check_old_build(donor, saved.configuration)
    if problems and not force:
        raise WorktreeError("\n".join(problems) + "\nUse --force to go on.")
    # The name is ASCII, so its length in characters is its length in bytes.
    name = fit_name(branch, len(os.fsencode(donor)) - len(os.fsencode(parent)) - 1)
    path = os.path.join(parent, name)
    if os.path.exists(path):
        raise WorktreeError("%s exists already" % path)
    problem = relocate.root_problem(donor, path)
    if problem:
        raise WorktreeError(problem)
    exists = subprocess.run(
        ["git", "-C", donor, "show-ref", "--verify", "--quiet", "refs/heads/" + branch]
    ).returncode == 0
    if exists:
        log("branch %s exists; check it out in %s" % (branch, path))
        git(donor, "worktree", "add", "--", path, branch)
    else:
        log("new branch %s at %s in %s" % (branch, start[:10], path))
        git(donor, "worktree", "add", "-b", branch, "--", path, start)
    try:
        restore_mod.restore(donor, path, force=force, log=log)
    except BaseException:
        _undo(donor, path, branch, new_branch=not exists, log=log)
        raise
    return path
