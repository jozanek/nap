# nap

**N**o **A**bsolute **P**aths: reuse a SwiftPM or cargo build folder in another git worktree.

*Why the name?* A build folder is full of absolute paths, and they are the
reason it cannot move to another folder. `nap` replaces them, so the build can
move, and your new worktree can take a nap while the old build does the work.
(Yes, the other NAP too: nobody should be forced to build the same thing twice.)

Each git worktree has its own `.build` folder. A large app needs 0.8 to 1.4 GB
and 90 to 140 seconds for the first build. If you use many worktrees (for
example one per AI agent session), disk fills up and every session waits for
a full build.

`nap` copies the `.build` folder of a finished worktree into a new
worktree, and makes the copy valid there. The next `swift build` compiles only
the files that changed.

Status: version 0.1, early. macOS only. See [Limits](#limits).

**For a Rust project, go to [Cargo projects](#cargo-projects).** The other sections
are about Swift packages.

## Quick start

You need two worktrees whose root paths have **the same length**, for example
`~/work/wt-a` and `~/work/wt-b`.

```sh
# 1. Build the first worktree (the donor). `build` adds the file hashing flag
#    (on Swift 6.3 and newer) and saves your flags in wt-a/.build/nap.json.
./bin/nap build ~/work/wt-a                     # or: build ~/work/wt-a -- -debug-info-format none

# 2. Restore the build folder of wt-a into wt-b. The flags come from wt-a.
./bin/nap restore ~/work/wt-a ~/work/wt-b

# 3. Build in wt-b. Only changed files compile.
./bin/nap build ~/work/wt-b

# 4. Run tests with the same flags. (Plain `swift test` would use other flags
#    and compile everything again.)
./bin/nap test ~/work/wt-b -- --filter MyTests

# 5. Optional: delete the linked binaries to save disk. The next build or test links them again.
./bin/nap trim ~/work/wt-b
./bin/nap trim ~/work/wt-a                      # the donor too
```

All build and test commands in both worktrees must use the same flags,
because the flags change the compiler command line. `build` and `test` do this
for you. If you call `swift build` yourself, give the same flags every time
(see `wt-b/.build/nap.json`).

## Commands

| Command | What it does |
|---|---|
| `build ROOT [-- FLAGS]` | `swift build` with the saved flags. Flags that you give are saved after a build that worked. Adds the file hashing flag if your toolchain knows it, and removes it if not, also for saved flags. `--no-tests` skips the test targets, and this choice is saved too. Without `--no-tests`, the saved choice is used. To build the test targets again, give the flags again after `--`. |
| `test ROOT [-- ARGS]` | `swift test` with the saved flags. |
| `restore OLD NEW [-- FLAGS]` | Clone `OLD/.build` to `NEW/.build`, replace the root path, plan the build, fix the compiler argument hashes. The flags default to the ones saved in OLD, and so does the choice of `--no-tests`. If OLD has none (it was built with plain `swift build`), give them after `--`. If every module matches, the flags are proven right, and `nap` saves them in OLD too. |
| `refresh DONOR [--remote origin] [--branch main]` | Move the donor to the latest commit of the main branch (detached) and build it. The donor must be clean. |
| `new DONOR BRANCH [--base REF] [--parent DIR]` | Make a git worktree for BRANCH, with a path of the same length as the donor path, start the branch at the donor's commit, and restore the donor's build into it. |
| `trim ROOT [--dry-run] [--configuration debug\|release]` | Delete the output files of the link commands. Without `--configuration`, it uses the configuration in the saved flags. |
| `status OLD NEW` | Check that OLD is a good donor for NEW. A `PROBLEM` line means that `nap restore OLD NEW` would stop, and it ends with the next step. It uses the same checks as `restore` and `new`. It also shows the commit difference and uncommitted changes. |
| `doctor ROOT` | Check that this tool computes the same argument hash as your `swift-driver`. |
| `gen-options Options.swift OUT.json` | Make a new options table for a newer `swift-driver`. |

The options of `nap` (`--force`, `--no-tests`, `--configuration`, `--dry-run`)
work before or after the folders. `--force` skips only the problems of the old
build that make a restore slow, but not wrong: a missing manifest, no Swift
module that compiles file by file (as in a release build), or a build without
the hashing flag. Everything after the first `--` goes to `swift`, also a word
that looks like an option of `nap`.

A value for `--remote`, `--branch` or `--base`, and a branch name for `new`,
must not start with `-`. `nap` refuses it, because git would read it as an
option. `nap` also checks that a branch name is valid, and that `--base` is a
commit.

## Many worktrees or agent sessions

The saving is largest when the donor and the new worktree are at nearly the
same commit. So use this routine:

1. **Make one donor worktree and keep it on the latest main branch.** Give
   its folder a name of at least 8 characters, for example `wt-donor`. Make a
   normal clone or worktree, then `nap build ~/work/wt-donor`.
   To update it later, run `nap refresh ~/work/wt-donor`. The donor
   keeps its path, so this is a normal incremental build and is cheap. Do not
   build in the donor while someone restores from it.
2. **Make every new worktree with `new`.**
   `nap new ~/work/wt-donor my-branch` makes the worktree next to the
   donor, with a path of the same length (the folder name starts with the
   branch name and is padded or cut to fit). The new branch starts at the
   donor's commit, so only your own changes compile again. The command ends
   with the path of the new worktree.
3. **Build and test there.** `nap build NEW` and `nap test NEW`.
4. **Trim idle worktrees and the donor.** `nap trim ROOT` frees the
   large linked binaries. A build or test links them again in a few seconds.
5. **Delete the `.build` folder of a worktree that nobody uses.** A restore
   takes about 10 seconds, and the build after it is much shorter than a
   clean build.

The files that differ between the donor and the new worktree compile again,
and so do the files that depend on them. In our tests, a donor that was 86
files away from the pull request's base made 80% of the objects compile
again. So refresh the donor before you start a branch.

Even with a perfect donor, the saving depends on what the change touches.
A change to a type that many files use makes most files compile again (one
pull request made 73% of the objects compile again with a donor at its exact
base commit; another made 8%).

An agent can learn this routine from the skill in
[`skills/nap/SKILL.md`](skills/nap/SKILL.md). Link or copy the folder
`skills/nap` into the skill folder of your agent, for example
`~/.agents/skills/nap`. Then name the donor in the instructions of your
project, for example: "Make worktrees with `nap new`, and build and test
only with `nap`. The donor is `~/work/wt-donor`."

## Results

Measured with a large open-source Swift app (about 700 source files, debug
build, tests included). The disk numbers come from a separate APFS volume, so
other programs cannot disturb them. The "donor" worktree and the new worktree
are two commits that differ in 7 files.

The test builds used `-debug-info-format none --disable-index-store`. With the
default flags the same app needs 1.4 GB per build. We did not measure the
restore with the default flags.

| | Disk | Time |
|---|---|---|
| Clean build (what a new worktree costs today) | 758 MiB | 97 s |
| After `restore` and the build | 335 MiB (56% less) | 23 s |
| After `restore`, the build and `trim` | 135 MiB (82% less) | 23 s, and 2 s to link again |

Other facts from the same test:
- All 396 app objects and 287 test objects are identical to a clean build.
  (We compared them after we set the module hash and the UUID to zero.)
- The tests of the changed suite pass after `trim`. `swift test` links the
  binaries again by itself.
- `trim` alone saves 199 MiB (26%) on any build, also on a clean one.
- The saving depends on how far a change spreads through the code, not on
  the number of changed files. A change to a type that many files use makes
  most files compile again:

| Difference between donor and new worktree | Objects compiled | Disk after `trim` | Saving vs. clean build |
|---|---|---|---|
| 7 files | 55 | 135 MiB | 82% |
| 9 files (a pull request, test by a second user) | 498 | about 310 MiB (estimate) | about 60% |
| 41 files | 639 | 339 MiB | 55% |
| 254 files | 681 | 324 MiB | 57% |

  In the 9-file case, the build took 82 s instead of 98 s.

## Limits

- **Two ways to handle file times, chosen by your toolchain.** A new worktree
  has new file times, and swift-driver would compile every file again.
  On Swift 6.3 and newer (Xcode 26), `nap` uses the driver flag
  `-enable-incremental-file-hashing`: the driver compares file contents.
  On older toolchains (Xcode 16 and Swift 6.1 are tested in CI), `nap` copies
  the file time from the donor to every source file that has the same bytes.
  Changed files keep their own time, so they always compile. The copy reads
  all source files of both worktrees once (a second for 50 MB).
- **The root paths must have the same length in bytes.** The tool replaces the
  old path by the new path in binary files, and no offset may move. A symlink
  does not help: SwiftPM resolves it to the real path. `nap new` solves this
  for new worktrees: it picks a folder name of the right length.
- **Non-ASCII characters must be in the part that both paths share.**
  `/Users/jörg/work/wt-a` and `/Users/jörg/work/wt-b` are fine. If the two
  paths differ at a non-ASCII character, `nap` refuses. Clang stores such a
  byte in more bits than an ASCII byte in its module files, so the two paths
  do not swap in place.
- **`.build` must be a real folder, not a symlink.** A copy of a symlink points
  to the same folder, so the new worktree would share the build of the donor.
  `restore` refuses a symlink in OLD or NEW. `new` refuses a symlink in the
  donor before it changes git. `status` reports it.
- **On Swift 6.3 and newer, the donor must be built with `-Xswiftc -enable-incremental-file-hashing`.**
  `nap build` adds the flag. If you build with plain `swift build`, add it yourself.
- **Same flags, same toolchain, same machine.** A different flag changes the
  command line. The tool then leaves that module alone and the compiler
  builds it in full. This is safe, but there is no speed-up. Use
  `nap build` and `nap test`: they always use the saved flags.
- **Debug builds only.** In a release build, SwiftPM compiles each module as a
  whole, so a restore saves nothing. nap reads `-c release` from the flags.
  `restore` and `new` then refuse the donor, `status` reports it, and `doctor`
  stops with the same message. `--force` goes on, but every module compiles in
  full. `build`, `test` and `trim` do not refuse a release build.
- **Only the SwiftPM native build system.** `xcodebuild` and Xcode projects are
  not tested.
- **Swift modules only.** A C, C++ or Objective-C target compiles again after
  a restore. Clang keeps no state between builds, and its command line holds
  the new root path. In a test with a small C target, the build after a
  restore compiled the C file and skipped the Swift files.
- **A killed restore can leave a folder `.build-nap-*` in the new worktree.** git
  ignores it. Delete it if no restore runs there.
- **Same APFS volume.** The clone needs both folders on one volume. On two
  volumes, the copy uses disk space. `restore`, `new` and `status` warn about this.
- **File times.** If you change a file but keep its old file time (for
  example with `cp -p` or `rsync -t`), swift-driver does not see the change.
  This is how swift-driver works, with or without this tool.
- **Options table.** The table comes from the swift-driver source of Swift
  6.3 and was tested with Xcode 26 (swift-driver 1.148.6). Run `doctor` after
  a toolchain update.

## Does it work for my project?

Build a worktree with `nap build`, then run this in it:

```sh
nap doctor ~/work/wt-donor
```

If it prints `All modules match.`, the tool understands your toolchain and
your build flags. If a module does not match, `restore` does no harm: it
leaves that module alone and the compiler builds it in full. Please open an
issue and add the output of `nap doctor`, `swift --version`,
`xcodebuild -version` and the contents of `.build/nap.json`.

We tested one app with Xcode 26 and Swift 6.3.3, and a small package on
Xcode 16.4 (Swift 6.1.2) in CI. Projects with plug-ins,
macros or binary targets may behave differently.

## Why it is safe

The compiler keeps one hash of its command line in each module's build record
(`primary.priors`). If the hash is different, it forgets everything and
builds the module in full.

`restore` computes the hash of the new command line. It writes the new hash
only if the same command line, moved back to the old root path, has exactly
the hash that the old build record holds. So the new command line is the old
one in a new folder. In every other case the record stays as it is. The
compiler then does the full build of that module. A wrong guess costs time,
never correctness. The known gaps in this rule are rare. They are listed in
"The check that makes it safe" in [docs/design.md](docs/design.md).

More details are in [docs/design.md](docs/design.md).

## Cargo projects

A folder with a `Cargo.toml` and no `Package.swift` is a cargo project. `nap` clones
its `target` folder from a donor. Then cargo compiles only the packages of your
own repository, and rustc reuses most of the work that the donor did for them.

These points are different from Swift:

- The paths can have any length. `nap new` uses the branch name as the folder name.
- Only the donor needs `nap build`. In all other worktrees, use plain `cargo`.
- `nap trim` also makes the files smaller, and cargo compiles nothing after it.

### Set up one time

1. **Write a cargo config file above your worktrees.** For worktrees in `~/work`, this
   is `~/work/.cargo/config.toml`. cargo reads it in every folder below `~/work`.

   ```toml
   [build]
   rustc-wrapper = "/path/to/nap/nap/cargo/nap-rustc"

   [profile.dev]
   debug = "line-tables-only"
   ```

   The wrapper lets rustc use the incremental data of the donor. Without it, the first
   build in a new worktree compiles your own packages in full. `nap restore` then
   prints these lines with the right path.

   `debug` is your choice, and `nap` does not need it. In our test project it saves more
   space than any other setting. A backtrace still shows the file and the line, but a
   debugger shows no local variables.

2. **Make the donor, and build it with each cargo command that you use.** `nap` saves
   the commands and compresses the build.

   ```sh
   git worktree add --detach ~/work/donor origin/main
   nap build ~/work/donor -- test --no-run
   nap build ~/work/donor -- clippy --all-targets
   ```

### Use it

```sh
nap new ~/work/donor my-branch                  # makes the worktree ~/work/my-branch
cargo test                                      # run this in ~/work/my-branch, as usual
nap trim ~/work/my-branch --keep-incremental    # before a break: smaller, and the next build is as fast
nap trim ~/work/my-branch                       # when the work is finished: as small as possible
nap refresh ~/work/donor                        # move the donor to the latest main and build it again
nap trim-idle ~/work/donor                      # trim all worktrees that nobody uses now
```

If another tool made the worktree, run `nap restore ~/work/donor WORKTREE` before the
first cargo command.

| Command | What it does for a cargo project |
|---|---|
| `build ROOT [-- COMMAND]` | Run `cargo COMMAND`, for example `-- test --no-run`. `nap` saves the command after a build that worked: one for each of `bench`, `build`, `check`, `clippy`, `nextest` and `test`. Without a command, it runs all saved ones. Then it does the same as `trim --keep-incremental`. |
| `restore OLD NEW` | Clone `OLD/target` to `NEW/target`, without the packages of your own repository. |
| `new DONOR BRANCH` | Make a worktree at the donor's commit and restore the build into it. The options `--base` and `--parent` work too. |
| `refresh DONOR` | Move the donor to the latest commit of the main branch, and run its saved commands. |
| `trim ROOT [--keep-incremental] [--dry-run]` | Delete the incremental data and the object files that no program uses, and compress the rest. |
| `trim-idle DONOR [--idle MINUTES] [--full-after HOURS] [--dry-run]` | Trim all worktrees of the repository that nobody uses now, also the main one, but not DONOR and no worktree where `nap build` ran. 30 minutes after the last build, it does the same as `trim --keep-incremental`. 24 hours after it, or with less than 1 GiB free on the disk, it does the same as `trim`. |
| `status OLD NEW` | Check that OLD is a good donor for NEW. |

`test` and `doctor` are only for Swift packages.

### Trim idle worktrees automatically

`nap` does not start `trim-idle` by itself. Let a scheduler start it, for example every
30 minutes. These points make that safe:

- It skips a worktree where cargo or `nap` runs, and it does not wait.
- It skips a worktree that is trimmed already, and one that has no build of its own yet.
- It skips each worktree where `nap build` ran, because that is a donor too.
- The exit code is 1 if a trim failed, also if only some files failed. The other worktrees
  are trimmed anyway, and the next run tries the failed one again.

It also has a cost:

- **Other builds are slower during a trim,** although it runs with a low priority. In six
  tests on a busy computer, they took 1.4 to 2.4 times as long. A run took 5 to 46 seconds.
- **A build waits if its own worktree is trimmed at that moment.** In our tests, this was
  19 seconds at most.
- **After 24 hours, the next build after an edit is slower,** because the incremental data
  is gone. To keep the data for a week, use `--full-after 168`.

Only a build counts as use. If you run a program or tests and cargo compiles nothing, the
worktree is idle. The programs stay, and cargo still compiles nothing.

**Give it the real donor.** `trim-idle` cannot see a donor that you built with plain cargo.
After 24 hours it deletes the incremental data there, and the first build in the next
worktrees is slower.

### Results for cargo

Measured with a large open-source command line tool (366 packages, 100 integration
tests), on a separate APFS volume and an M3 Pro. "Build" is `cargo test --no-run` for the
unit tests and 6 integration tests, and then `cargo clippy --all-targets`. All rows from
`nap new` on use the config file from above, so also `line-tables-only`. We ran most
steps only once, so small differences mean nothing.

| | Own data | Time | CPU time |
|---|---|---|---|
| Plain cargo, first build in a new worktree | 4,449 MiB | 81 s | 460 s |
| The same with `line-tables-only` | 3,533 MiB | 67 s | 375 s |
| Plain cargo, next build after a small edit | 4,423 MiB | 14 s | 47 s |
| **`nap new`** | 14 MiB | 4 s | 3 s |
| **First build after it, with a small edit** | 1,990 MiB | 15 s | 62 s |
| `nap trim --keep-incremental` | 844 MiB | 6 s | 34 s |
| Next build after a small edit | 1,954 MiB | 13 s | 53 s |
| `nap trim` | about 200 MiB | 4 to 8 s | 14 to 26 s |
| Next build after a small edit | 2,248 MiB | 46 s | 162 s |
| The donor, one time for all worktrees | 1,286 MiB | 100 s | 468 s |

After both trims, cargo compiled nothing. 1,695 tests gave the same results in the donor
and in a trimmed worktree.

We also measured `trim-idle` in two projects, with worktrees that had a small edit and a
build. Plain cargo used `line-tables-only` too. For the test, we made both times shorter.
The first rows are the own data of one worktree. The last two rows count the donor too.
Its size stays the same, so with more worktrees you save more.

| | Command line tool | Server |
|---|---|---|
| Plain cargo, one worktree | 2,490 MiB | 7,399 MiB |
| After 30 minutes without a build | 80% less | 82% less |
| After 24 hours without a build | 94% less | 88% less |
| 3 worktrees and the donor, after 30 minutes | 69% less | 74% less |
| 3 worktrees and the donor, after 24 hours | 83% less | 80% less |

### Limits for cargo

- **We tested cargo 1.100.1,** with its new folder layout and with the one of older versions.
- **Use the commands of the donor.** Other features or another profile compile the
  dependencies again.
- **Do not run `nap trim` without `--keep-incremental` on the donor.** The next worktrees
  would have no incremental data.
- **Do not set the variable `CI` when you build the donor.** With it, cargo 1.99 and newer
  make no incremental data. The first build in a new worktree still works, but it is slower.
- **If you remove `nap`, remove the wrapper from the config file too.** cargo stops with
  an error if it cannot start the wrapper.
- **Start a debugger in the root of the worktree.** The debug info holds `.` in place of
  the path of the worktree. In another folder, lldb finds the source files only after
  `settings set target.source-map . /path/to/worktree`.
- **cargo can use only one wrapper.** So `nap` does not work together with sccache.
- **The wrapper uses an unstable option of rustc.** All unstable language features stay
  off. If a new Rust version removes the option, the build stops with an error.
- **`cargo vendor` and another build folder** (`CARGO_TARGET_DIR`) are not supported.
- **A killed restore can leave a folder `.target-nap-*` in the new worktree.** git
  ignores it. Delete it if no restore runs there.

[docs/design.md](docs/design.md) explains how this works, and lists the known gaps.

## Tests

```sh
python3 -m unittest discover -s tests -t .      # fast tests, no Swift and no Rust needed
python3 tests/run_all.py                         # all tests, with real Swift and cargo builds and git
```

The second command needs the network, because `pip` gets `setuptools` for one test.

Python 3.9 or newer, standard library only.

## Licence

Zero-Clause BSD (0BSD): do what you want, see [LICENSE](LICENSE).

One file is not covered: `nap/swift/data/swift-driver-options.json` is
derived from `Options.swift` of the [swift-driver](https://github.com/swiftlang/swift-driver)
project and stays under the Apache License 2.0. See
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

nap is not affiliated with or endorsed by Apple. Swift, Xcode, macOS
and APFS are trademarks of Apple Inc.
