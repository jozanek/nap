"""The verdict on a donor (OLD) and the folder that gets its build (NEW).

Each kind of project has its own `check`, in `swift/donor.py` and in `cargo/restore.py`.
Both return a Verdict. Here is what they share.

`restore`, `new` and `status` all use the same `check`, so they find the same problems in
the same order. Each command decides only what to do with the verdict: `restore`
stops, `new` stops before it changes git, and `status` prints it.
"""
import os
from typing import List, NamedTuple

# What a finding does to a restore.
WRONG = "wrong"  # it can not work, or it would change the wrong folder: always stop
SLOW = "slow"  # its result is right, but the next build compiles too much: stop, or go on with --force
NOTE = "note"  # it works: go on with a warning


class Finding(NamedTuple):
    effect: str
    # A WRONG or SLOW text ends with the next step. The skill tells an agent to follow it.
    text: str


class Verdict(NamedTuple):
    """The findings of `check`, in the order of the checks."""

    findings: List[Finding]

    def error(self, force=False):
        """The text to stop with, or None. FORCE skips the SLOW findings."""
        stop = [f for f in self.findings if f.effect == WRONG or (f.effect == SLOW and not force)]
        if not stop:
            return None
        text = "\n".join(f.text for f in stop)
        return text + "\nUse --force to go on." if all(f.effect == SLOW for f in stop) else text

    def warnings(self, force=False):
        """The texts to warn with. With FORCE, this includes the SLOW findings."""
        return [f.text for f in self.findings if f.effect == NOTE or (f.effect == SLOW and force)]


def same_folder(folder):
    return Finding(WRONG, "OLD and NEW are the same folder: %s. Give another folder as NEW." % folder)


def volumes(old, new):
    # `nap new` asks before NEW exists. `restore` asks again when git has made it.
    if not (os.path.isdir(old) and os.path.isdir(new)) or os.stat(old).st_dev == os.stat(new).st_dev:
        return []
    return [Finding(NOTE, "the two folders are on different volumes. The clone will use disk space.")]


_LINK_ADVICE = {
    "OLD": "Use a real folder.",
    "NEW": "Remove the link, not the folder behind it. If a branch tracks the link, remove it from the branch.",
}


def build_problem(build, role):
    """Say why the build folder BUILD can not be cloned or changed, or return None.

    ROLE is "OLD" (the donor) or "NEW" (the worktree that gets the clone). It
    changes the advice: the donor needs a real folder, and NEW needs no build folder.

    A symlink is the problem. `cp` copies a symlink as a symlink. Then the new
    worktree would share the build folder of the donor, and we would change the donor.
    """
    # With a trailing slash, `islink` follows the link and says False.
    if os.path.islink(build.rstrip(os.sep)):
        return "%s is a symlink. %s" % (build, _LINK_ADVICE[role])
    return None
