import argparse
import sys

from . import __version__, doctor as doctor_mod, manifest, options, restore as restore_mod, swift
from . import status as status_mod, trim as trim_mod, worktree


def _after_dashes(values):
    values = list(values or [])
    if values and values[0] == "--":
        values = values[1:]
    return values


def cmd_build(args):
    flags = _after_dashes(args.flags)
    result = swift.build(args.root, flags or None, build_tests=not args.no_tests)
    return result.returncode


def cmd_test(args):
    try:
        return swift.test(args.root, _after_dashes(args.flags)).returncode
    except swift.NoFlagsError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2


def cmd_restore(args):
    try:
        result = restore_mod.restore(args.old, args.new, _after_dashes(args.flags) or None,
                                     build_tests=not args.no_tests, force=args.force,
                                     configuration=args.configuration)
    except restore_mod.RestoreError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    bad = [m for m, s in result if s not in ("patched", "already right")]
    if bad:
        print("note: these modules will compile in full: " + ", ".join(bad))
        print("      The flags must be the flags of the old build, in the same order.")
        print("      Compare them with the compile commands in %s/.build/debug.yaml." % args.old)
    print("Done. Now run `nap build %s`." % args.new)
    return 0


def cmd_refresh(args):
    try:
        return worktree.refresh(args.donor, args.remote, args.branch)
    except worktree.WorktreeError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2


def cmd_new(args):
    try:
        path = worktree.new_worktree(args.donor, args.branch, base=args.base, parent=args.parent, force=args.force)
    except (worktree.WorktreeError, restore_mod.RestoreError) as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    print("Created worktree: %s" % path)
    print("Now run `nap build %s`." % path)
    return 0


def _no_build(args, error):
    if args.configuration == "release":
        # `nap build` saves the flags that it gets, so `-c release` would replace the saved flags.
        advice = ("Make a release build of %s first. `nap build %s -- -c release` makes one, "
                  "but it also replaces the saved flags of %s." % (args.root, args.root, args.root))
    else:
        advice = "Build %s first with `nap build %s`." % (args.root, args.root)
    print("error: %s does not exist. %s" % (error.path, advice), file=sys.stderr)
    return 2


def cmd_trim(args):
    try:
        removed = trim_mod.trim(args.root, dry_run=args.dry_run, configuration=args.configuration)
    except manifest.NoManifest as e:
        return _no_build(args, e)
    total = sum(size for _, size in removed)
    for path, size in removed:
        print("%s %8.1f MiB  %s" % ("would delete" if args.dry_run else "deleted", size / 2**20, path))
    print("%.1f MiB %s" % (total / 2**20, "would be freed" if args.dry_run else "freed"))
    return 0


def cmd_status(args):
    for line in status_mod.status(args.old, args.new, args.configuration):
        print(line)
    return 0


def cmd_doctor(args):
    try:
        result = doctor_mod.doctor(args.root, configuration=args.configuration)
    except manifest.NoManifest as e:
        return _no_build(args, e)
    for module, state in result:
        print("%-28s %s" % (module, state))
    ok = all(s == "match" for _, s in result) and bool(result)
    print("All modules match." if ok else "Some modules do not match: `restore` will not speed up those modules.")
    return 0 if ok else 1


def cmd_gen_options(args):
    n = options.generate(args.options_swift, args.out)
    print("%d options written to %s" % (n, args.out))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="nap", description="Reuse a SwiftPM build folder in another git worktree.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp):
        sp.add_argument("--configuration", default="debug", choices=["debug", "release"])

    sp = sub.add_parser("build", help="swift build with the saved flags (the flags are saved if you give them)")
    sp.add_argument("root", help="the worktree")
    sp.add_argument("--no-tests", action="store_true", help="do not build the test targets")
    sp.add_argument("flags", nargs=argparse.REMAINDER, help="-- and extra `swift build` flags")
    sp.set_defaults(func=cmd_build)

    sp = sub.add_parser("test", help="swift test with the saved flags")
    sp.add_argument("root", help="the worktree")
    sp.add_argument("flags", nargs=argparse.REMAINDER, help="-- and `swift test` arguments, for example --filter X")
    sp.set_defaults(func=cmd_test)

    sp = sub.add_parser("restore", help="clone OLD/.build into NEW and make it valid there")
    sp.add_argument("old", help="worktree with a finished build")
    sp.add_argument("new", help="worktree without a .build folder; its path must have the same length in bytes")
    sp.add_argument("--force", action="store_true", help="go on although OLD has problems")
    sp.add_argument("--no-tests", action="store_true", help="the old build did not build the test targets")
    common(sp)
    sp.add_argument("flags", nargs=argparse.REMAINDER,
                    help="-- and the flags of the old build (default: the flags saved by `nap build`)")
    sp.set_defaults(func=cmd_restore)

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

    sp = sub.add_parser("trim", help="delete the linked binaries (the next build links them again)")
    sp.add_argument("root")
    sp.add_argument("--dry-run", action="store_true")
    common(sp)
    sp.set_defaults(func=cmd_trim)

    sp = sub.add_parser("status", help="tell how good OLD is as a donor for NEW")
    sp.add_argument("old")
    sp.add_argument("new")
    common(sp)
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("doctor", help="check that the arguments hash matches your swift-driver")
    sp.add_argument("root", help="a worktree with a finished build")
    common(sp)
    sp.set_defaults(func=cmd_doctor)

    sp = sub.add_parser("gen-options", help="make the options table from swift-driver's Options.swift")
    sp.add_argument("options_swift")
    sp.add_argument("out")
    sp.set_defaults(func=cmd_gen_options)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
