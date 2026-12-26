import argparse
import os
import shlex
import sys

from . import __version__, status as status_mod, worktree
from .cargo import build as cargo_build, idle as cargo_idle, project as cargo_project, restore as cargo_restore
from .cargo import trim as cargo_trim
from .restore import RestoreError
from .swift import build as swift_build, compiled, doctor as doctor_mod, flags as flags_mod, manifest, options
from .swift import restore as swift_restore, trim as swift_trim
from .swift.toolchain import Toolchain, ToolchainError


def _split_at_dashes(argv):
    """Split ARGV at the first `--`. Return (our arguments, the flags for swift or cargo after it)."""
    if "--" in argv:
        i = argv.index("--")
        return argv[:i], argv[i + 1:]
    return argv, []


def _build_tests(args):
    """`--no-tests` gives False. Without it, None: use the saved choice."""
    return False if args.no_tests else None


def _log(text):
    """Show a line of progress on stdout. A line that starts with `warning:` goes to stderr, like an `error:` line."""
    stream = sys.stderr if text.startswith("warning:") else sys.stdout
    try:
        # With a pipe, stdout is buffered. Without the flush, `2>&1` would show a warning before the lines that came first.
        print(text, file=stream, flush=True)
    except BrokenPipeError:
        pass  # The reader is gone, for example `| head -1`. An error here would stop the work, or its rollback.


def _refuse(given, what, project):
    """Stop if the user gave an option that does nothing for this kind of PROJECT."""
    if given:
        raise cargo_project.CargoError("%s does nothing for a %s." % (what, project))


def cmd_build(args):
    if cargo_project.is_project(args.root):
        _refuse(args.no_tests, "`--no-tests`", "cargo project")
        code = cargo_build.build(args.root, args.flags, log=_log)
    else:
        code = swift_build.build(args.toolchain, args.root, args.flags or None,
                                 build_tests=_build_tests(args)).returncode
    if code != 0 and args.flags:
        print("note: the build failed, so the flags were not saved. Give them again.", file=sys.stderr)
    return code


def cmd_test(args):
    if cargo_project.is_project(args.root):
        raise cargo_project.CargoError("`nap test` is for Swift packages. Run `cargo test` in %s." % args.root)
    return swift_build.test(args.toolchain, args.root, args.flags).returncode


def _print_cargo_advice(root):
    """Name the commands that built the donor. The same features and the same profile use its build again."""
    print("Now run cargo in %s." % root)
    commands = cargo_build.load(root).commands
    if commands:
        print("The donor has the build of these commands:")
    for command in commands:
        print("  cargo " + shlex.join(command))


def cmd_restore(args):
    if cargo_project.is_project(args.old):
        _refuse(args.no_tests, "`--no-tests`", "cargo project")
        _refuse(args.flags, "a flag after `--`", "cargo project")
        cargo_restore.restore(args.old, args.new, force=args.force, log=_log)
        _print_cargo_advice(args.new)
        return 0
    result = swift_restore.restore(args.toolchain, args.old, args.new, args.flags or None,
                                   build_tests=_build_tests(args), force=args.force,
                                   log=_log)
    bad = [m for m, s in result if s not in (compiled.PATCHED, compiled.ALREADY_RIGHT)]
    if bad:
        print("note: these modules will compile in full: " + ", ".join(bad))
        print("      This is right for a dependency that has a new identity (for example, from another folder).")
        print("      If not, the flags must be the flags of the old build, in the same order.")
        print("      Compare them with the compile commands in %s/.build/debug.yaml." % args.old)
    print("Done. Now run `nap build %s`." % args.new)
    return 0


def cmd_refresh(args):
    return worktree.refresh(args.toolchain, args.donor, args.remote, args.branch, log=_log)


def cmd_new(args):
    path = worktree.new_worktree(args.toolchain, args.donor, args.branch, base=args.base, parent=args.parent,
                                 force=args.force, log=_log)
    print("Created worktree: %s" % path)
    if cargo_project.is_project(args.donor):
        _print_cargo_advice(path)
    else:
        print("Now run `nap build %s`." % path)
    return 0


def _no_build(root, configuration, error):
    if configuration == flags_mod.saved_configuration(root):
        advice = "Build %s first with `nap build %s`." % (root, root)
    else:
        # `nap build` saves the flags that it gets, so `-c` would replace the saved flags.
        advice = ("Make a %s build of %s first. `nap build %s -- -c %s` makes one, "
                  "but it also replaces the saved flags of %s." % (configuration, root, root, configuration, root))
    print("error: %s does not exist. %s" % (error.path, advice), file=sys.stderr)
    return 2


def cmd_trim(args):
    if cargo_project.is_project(args.root):
        _refuse(args.configuration, "`--configuration`", "cargo project")
        savings = cargo_trim.trim(args.root, keep_incremental=args.keep_incremental, dry_run=args.dry_run, log=_log)
        for line in cargo_trim.report(savings, dry_run=args.dry_run):
            print(line)
        return 0
    _refuse(args.keep_incremental, "`--keep-incremental`", "Swift package")
    configuration = args.configuration or flags_mod.saved_configuration(args.root)
    try:
        removed = swift_trim.trim(args.root, dry_run=args.dry_run, configuration=configuration)
    except manifest.NoManifest as e:
        return _no_build(args.root, configuration, e)
    total = sum(size for _, size in removed)
    for path, size in removed:
        print("%s %8.1f MiB  %s" % ("would delete" if args.dry_run else "deleted", size / 2**20, path))
    print("%.1f MiB %s" % (total / 2**20, "would be freed" if args.dry_run else "freed"))
    return 0


def cmd_trim_idle(args):
    if not cargo_project.is_project(args.donor):
        raise cargo_project.CargoError("`nap trim-idle` is for cargo projects.")
    os.nice(10)  # A build that runs at the same time is more important.
    freed, code = 0, 0
    for result in cargo_idle.trim_idle(args.donor, idle=args.idle * 60, full_after=args.full_after * 3600,
                                       dry_run=args.dry_run, log=_log):
        _log("%s%s: %s" % ("warning: " if result.failed else "", result.root, result.text))
        freed += result.freed
        code = 1 if result.failed else code
    _log(cargo_trim.freed_text(freed, args.dry_run))
    return code


def cmd_status(args):
    for line in status_mod.status(args.toolchain, args.old, args.new):
        print(line)
    return 0


def cmd_doctor(args):
    if cargo_project.is_project(args.root):
        raise cargo_project.CargoError("`nap doctor` is for Swift packages.")
    try:
        result = doctor_mod.doctor(args.root)
    except manifest.NoManifest as e:
        return _no_build(args.root, flags_mod.saved_configuration(args.root), e)
    if not result:
        print("error: " + manifest.nothing_to_restore(args.root), file=sys.stderr)
        return 2
    for module, state in result:
        print("%-28s %s" % (module, state))
    ok = all(s == doctor_mod.MATCH for _, s in result)
    print("All modules match." if ok else "Some modules do not match: `restore` will not speed up those modules.")
    return 0 if ok else 1


def cmd_gen_options(args):
    n = options.generate(args.options_swift, args.out)
    print("%d options written to %s" % (n, args.out))
    return 0


def main(argv=None, toolchain=None):
    """Run `nap ARGV` and return the exit code. Without TOOLCHAIN, use the real one. No other code in nap makes it."""
    p = argparse.ArgumentParser(prog="nap", description="Reuse a SwiftPM or cargo build folder in another git worktree.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser(
        "build",
        help="swift build with the saved flags (the flags are saved if you give them), or the saved cargo commands",
        epilog="Everything after `--` is a flag for `swift build`. `nap` saves the flags after a build that worked. "
               "For a cargo project, it is one cargo command, for example `-- test --no-run`. `nap` saves one command "
               "of each name, and compresses the build. Use this for the donor, and plain cargo in the other worktrees.",
    )
    sp.add_argument("root", help="the worktree")
    sp.add_argument("--no-tests", action="store_true", help="Swift: do not build the test targets")
    sp.set_defaults(func=cmd_build, takes_flags=True)

    sp = sub.add_parser(
        "test",
        help="swift test with the saved flags (not for cargo)",
        epilog="Everything after `--` is an argument for `swift test`, for example `-- --filter X`.",
    )
    sp.add_argument("root", help="the worktree")
    sp.set_defaults(func=cmd_test, takes_flags=True)

    sp = sub.add_parser(
        "restore",
        help="clone the build folder of OLD into NEW and make it valid there",
        epilog="Swift: everything after `--` is the flags of the old build (default: the flags saved by `nap build`).",
    )
    sp.add_argument("old", help="worktree with a finished build")
    sp.add_argument("new", help="worktree without a build folder; Swift: its path must have the same length in bytes")
    sp.add_argument("--force", action="store_true", help="go on although OLD has problems")
    sp.add_argument("--no-tests", action="store_true", help="Swift: the old build did not build the test targets")
    sp.set_defaults(func=cmd_restore, takes_flags=True)

    sp = sub.add_parser("refresh", help="move the donor to the latest main and build it")
    sp.add_argument("donor")
    sp.add_argument("--remote", default="origin")
    sp.add_argument("--branch", default="main")
    sp.set_defaults(func=cmd_refresh)

    sp = sub.add_parser("new", help="make a worktree for BRANCH from the donor's commit and restore the build into it")
    sp.add_argument("donor", help="the donor worktree (clean, with a finished build)")
    sp.add_argument("branch", help="the branch to create (or check out, if it exists)")
    sp.add_argument("--base", help="start the new branch here (default: the commit of the donor)")
    sp.add_argument("--parent", help="the folder for the new worktree (default: the folder that holds the donor)")
    sp.add_argument("--force", action="store_true", help="go on although the donor has problems")
    sp.set_defaults(func=cmd_new)

    sp = sub.add_parser("trim", help="make a build smaller: delete the linked binaries (Swift), or the incremental "
                                     "data and unused files, and compress the rest (cargo)")
    sp.add_argument("root")
    sp.add_argument("--dry-run", action="store_true")
    sp.add_argument("--configuration", choices=["debug", "release"],
                    help="Swift: the build to trim (default: the configuration in the saved flags, or debug)")
    sp.add_argument("--keep-incremental", action="store_true",
                    help="cargo: keep the incremental data. Use this for a donor, and for a worktree in use.")
    sp.set_defaults(func=cmd_trim)

    sp = sub.add_parser(
        "trim-idle",
        help="cargo: trim all worktrees of the repository that nobody uses now, but not the donor",
        epilog="A worktree is in use as long as cargo writes files in its build folder. The command does not wait for a "
               "build that runs, and it skips a worktree that is trimmed already. So you can run it every few minutes. "
               "It also skips each worktree where `nap build` ran, because that is a donor too.",
    )
    sp.add_argument("donor", help="the donor worktree. nap does not trim it.")
    sp.add_argument("--idle", type=float, default=30, metavar="MINUTES",
                    help="trim a worktree this long after its last build, and keep the incremental data (default: 30)")
    sp.add_argument("--full-after", type=float, default=24, metavar="HOURS",
                    help="this long after its last build, delete the incremental data too (default: 24). With less "
                         "than 1 GiB free on the disk, this happens already after --idle.")
    sp.add_argument("--dry-run", action="store_true")
    sp.set_defaults(func=cmd_trim_idle)

    sp = sub.add_parser("status", help="tell how good OLD is as a donor for NEW")
    sp.add_argument("old")
    sp.add_argument("new")
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("doctor", help="Swift: check that the arguments hash matches your swift-driver")
    sp.add_argument("root", help="a worktree with a finished build")
    sp.set_defaults(func=cmd_doctor)

    sp = sub.add_parser("gen-options", help="make the options table from swift-driver's Options.swift")
    sp.add_argument("options_swift")
    sp.add_argument("out")
    sp.set_defaults(func=cmd_gen_options)

    own, args_for_swift = _split_at_dashes(sys.argv[1:] if argv is None else list(argv))
    args = p.parse_args(own)
    if args_for_swift and not getattr(args, "takes_flags", False):
        p.error("`%s` takes no flags after `--`" % args.command)
    args.flags = args_for_swift
    args.toolchain = toolchain or Toolchain()
    try:
        return args.func(args)
    except (RestoreError, ToolchainError, worktree.WorktreeError, swift_build.NoFlagsError,
            cargo_project.CargoError, OSError) as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    except manifest.NoManifest as e:
        print("error: %s does not exist." % e.path, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
