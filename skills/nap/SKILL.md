---
name: nap
description: Make git worktrees of a Swift package or a cargo project with `nap`, and build and test in them, so that a new worktree reuses the SwiftPM or cargo build of a donor worktree. Use it before you make a worktree, before you build or test with SwiftPM or cargo in a worktree, and when you review a pull request in its own worktree.
---

# Build worktrees with nap

Each git worktree has its own build folder: `.build` for SwiftPM, `target` for
cargo. A clean build of a large app takes minutes and 1 GB of disk or more.
`nap` clones the build folder of a **donor**, a worktree with a finished build,
into a new worktree and makes it valid there. The next build compiles only what
differs, and most disk blocks stay shared with the donor.

The project instructions name the donor, and a lock file if many sessions
share the donor. If they name no donor, ask the user before you make one.

A project with a `Cargo.toml` and no `Package.swift` is a cargo project. For it,
read "Cargo projects" below first. The sections "Build and test", "A worktree
that nap did not make" and "The donor" are for Swift packages.

## Make a worktree

Make every new worktree with `nap new`, not with `git worktree add`:

    nap new DONOR BRANCH [--base REF]

- The command prints `Created worktree: PATH`. Work in that path.
- The folder is next to the donor. Its name starts with the branch name and
  has the length that the restore needs.
- The new branch starts at the commit of the donor, or at REF. If BRANCH
  exists already, `nap new` checks it out as it is.
- A worktree that `nap new` made can be the donor of another one. Pick the
  donor whose commit is nearest to the commit that you need: then fewer
  files compile.

To review pull request N on GitHub:

1. `git fetch origin +pull/N/head:refs/pr/N`
2. `nap new DONOR pr-N-head --base refs/pr/N`
3. For more worktrees of the same pull request, for example its base or a
   fix on top of it, use the head worktree as the donor:
   `nap new HEAD_WORKTREE pr-N-base --base REF`
4. For a later round, fetch again, check out `refs/pr/N` in the head
   worktree, and build there again.

## Build and test

    nap build PATH
    nap test PATH -- --filter NAME

- Both use the flags saved in `PATH/.build/nap.json`. Do not run
  `swift build` or `swift test` yourself: other flags compile everything
  again.
- `nap build` builds the test targets too. Do not pass `--build-tests`.
- Flags after `--` in `nap build` replace the saved flags. Give them only to
  change the flags on purpose, and then give all of them. `--build-tests`
  alone after `--` leaves no flags, and everything compiles again.
- Arguments after `--` in `nap test` go to `swift test`, for example
  `--filter`, `--skip` or `--parallel`. They do not change the saved flags.
- If the saved flags hold `-debug-info-format none`, a debugger shows no
  variables. Ask the user before you change the flags.

When you finish your builds and tests, run `nap trim PATH`. It deletes the
linked binaries, about 200 MB in a large app. The next build or test links
them again in a few seconds.

## A worktree that nap did not make

An app or a person can make a worktree without nap. Before its first build,
run:

    nap status DONOR WORKTREE

- No `PROBLEM` line: run `nap restore DONOR WORKTREE`, then
  `nap build WORKTREE`.
- A `PROBLEM` line ends with the next step. In it, OLD is DONOR and NEW is
  WORKTREE. Never do a step that changes DONOR or moves WORKTREE. Do the
  other steps before you build. After a change in WORKTREE, run `nap status`
  again.
- If a `PROBLEM` line has no step that you can do, build without a restore:
  `nap build WORKTREE -- FLAGS`. FLAGS are the flags in
  `DONOR/.build/nap.json`. If that file is missing, ask the user for them.
- If `WORKTREE/.build` exists already, keep it. If it has no `nap.json`, add
  `-- FLAGS` to the build.

## The donor

- Never edit, build, test or check out in the donor yourself. Never delete
  the donor or its `.build`. Other worktrees restore from it.
- Keep the donor near the main branch. When its commit is a day old or more
  (`git -C DONOR log -1 --format=%cr`), run `nap refresh DONOR`, then
  `nap trim DONOR`. `refresh` needs a donor without uncommitted changes.
- If many sessions share the donor, run each command that reads or changes
  it under the lock file: `lockf -k -t 900 LOCK nap ...`. This holds for
  `refresh`, `trim`, `new` and `restore` with the donor as the source.
  Without the lock, a `refresh` can change the donor while `new` clones it.

## Cargo projects

Make the worktree with `nap new DONOR BRANCH`, as above. The folder has the name
of the branch. Then:

- **Build and test with plain `cargo` in the new worktree.** `nap new` prints the
  cargo commands that the donor was built with. Use the same features and the
  same profile. Other ones compile all dependencies again.
- **Before a long break, run `nap trim PATH --keep-incremental`.** The build gets
  smaller, and the next one is as fast as before. When the work is finished but
  the worktree stays, run `nap trim PATH`. It makes the build as small as possible,
  and only the first build after the next edit is slower. After both, cargo
  compiles nothing again.
- **To free space in all worktrees, run `nap trim-idle DONOR`.** It trims only
  worktrees that nobody uses now, and it does not touch the donor. Give it the
  donor that the project instructions name, never another worktree. It deletes
  the incremental data of a worktree 24 hours after its last build. If the disk
  has less than 1 GiB free, it does this after 30 minutes. Then the next build
  there after an edit is slower. This also holds for the worktrees of other
  sessions.
- **For a worktree that nap did not make,** run `nap status DONOR WORKTREE` before
  the first cargo command. With no `PROBLEM` line, run
  `nap restore DONOR WORKTREE`. If `WORKTREE/target` exists already, keep it and
  go on with cargo. If the last sentence of a `PROBLEM` line asks for a change in
  DONOR, do not do it: build with cargo, and tell the user.
- **Never run cargo in the donor yourself.** When its commit is a day old or more,
  run `nap refresh DONOR`. It also compresses the build, so do not run `nap trim`
  on the donor. nap and cargo wait for each other, so no lock file is needed.
- If cargo says that it cannot start `nap-rustc`, tell the user. A cargo config
  file above the worktree names this program.

## Limits

- For Swift, `nap` covers SwiftPM only. `xcodebuild` makes its own `.DerivedData`.
  Delete that folder when you no longer need it.
- If a nap command fails, or the donor is missing, build the normal way and
  tell the user what failed.
