"""Build a donor with cargo, and remember the commands.

`nap build DONOR -- ARGS` runs `cargo ARGS` and saves the command. `nap build DONOR`
and `nap refresh DONOR` run the saved commands again.

After that, we compress the build. This must happen before the first restore. A
worktree shares the blocks that it clones, so it would keep the large blocks of a
donor that is compressed later.
"""
import json
import os
import shlex
import subprocess
from typing import List, NamedTuple

from . import project, trim

FILE = "nap.json"
# `nap refresh` runs the saved commands again, so `cargo publish` must not get there.
COMMANDS = ("bench", "build", "check", "clippy", "nextest", "test")


class Saved(NamedTuple):
    commands: List[List[str]]  # the arguments of cargo, one list for each command
    wrapper: bool  # did the builds use nap's rustc wrapper?


def load(root):
    try:
        with open(os.path.join(root, project.TARGET, FILE), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return Saved([], False)
    return Saved(data["commands"], data["wrapper"])


def ran_in(target):
    """Did `nap build` run in the worktree of TARGET? If not, but its donor has the file, `restore` copied it."""
    try:
        return os.stat(os.path.join(target, FILE)).st_mtime > project.birth(target)
    except FileNotFoundError:
        return False


def _save(root, saved):
    with open(os.path.join(root, project.TARGET, FILE), "w", encoding="utf-8") as f:
        json.dump(saved._asdict(), f, indent=1)


def _name(command):
    """The name of a cargo command: its first word that is no option and no toolchain (`+nightly`)."""
    return next((word for word in command if not word.startswith(("+", "-"))), "")


def build(root, command=None, log=print):
    """Run `cargo COMMAND` in ROOT, or all saved commands. Return the exit code.

    We save the command after a build that worked. It replaces the saved command with the same name.
    """
    root = os.path.realpath(root)
    if command and _name(command) not in COMMANDS:
        raise project.CargoError(
            "`cargo %s` is no build command. Use one of these: %s." % (shlex.join(command), ", ".join(COMMANDS)))
    with project.locked([root], exclusive=True, log=log):
        saved = load(root)
        if not command and not saved.commands:
            raise project.CargoError(
                "%s has no saved cargo commands. Give one, for example `nap build %s -- test --no-run`." % (root, root))
        wrapper = project.uses_our_wrapper(root)
        if wrapper and not saved.wrapper:
            _forget_own_packages(root, log)
        for args in [command] if command else saved.commands:
            log("cargo " + shlex.join(args))
            code = subprocess.run(["cargo"] + args, cwd=root).returncode
            if code != 0:
                return code
        target = os.path.join(root, project.TARGET)
        if not project.profiles(target):
            raise project.CargoError(
                "cargo did not build in %s. nap needs this folder, so remove your setting for another one "
                "(`build.target-dir` or CARGO_TARGET_DIR)." % target)
        commands = saved.commands
        if command:
            commands = [c for c in commands if _name(c) != _name(command)] + [command]
        _save(root, Saved(commands, wrapper))
        for line in trim.report(trim.trim(root, keep_incremental=True, log=log)):
            log(line)
    return 0


def _forget_own_packages(root, log):
    """Let cargo compile the own packages of ROOT again.

    cargo does not see that the wrapper is new. So it would keep the incremental
    data that rustc made without it, and no other worktree can use that data.
    """
    target = os.path.join(root, project.TARGET)
    with project.locked(project.cargo_locks(target), exclusive=True, log=log):
        project.delete_units(target, project.own_packages(root))
