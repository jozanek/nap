# Design notes

These notes explain why the tool does what it does, and what we tried that
did not work.

The code for Swift packages is in `nap/swift`, and the code for cargo projects is in
`nap/cargo`. No file in one of them imports a file of the other one directly.
`nap/cargo/idle.py` still loads the Swift code through `nap/worktree.py`. The files
directly in `nap` are for both. Up to the section "Cargo projects", a Python file without a
folder in its name is in `nap/swift`.

## Why a build folder does not move

A SwiftPM build folder contains the absolute path of its root folder in many
places: dependency files (`.d`), build records (`.swiftdeps`, `.priors`),
Clang module files (`.pcm`), SwiftPM's own database (`build.db`) and its
manifest (`debug.yaml`). The compiler is deterministic. A second build at the
same path gives the same bytes. So the only hidden input is the root path.

Four things have to be right before the compiler reuses the old work in a
new folder.

### 1. The paths inside the files

`relocate.py` replaces the old root path by the new one in every file. The
two paths must have the same length in bytes, so no offset moves.

Normal text is easy. Clang module files (`.pcm`) are not. They are LLVM
bitstreams. A string is stored as one number per byte, 6 bits at a
time ("VBR6"), and it does not start on a byte border. A byte search does
not find it. So `relocate.py` also searches the first 256 KiB of each `.pcm`
file as a bit string.

The number of a byte is the value of a signed `char`. An ASCII byte takes 12
bits. A byte of 0x80 or more is a negative number, so it becomes a 64-bit
number and takes 78 bits. We saw this in a real file: the byte 0xC3 of "é" is
stored as 0xffffffffffffffc3. So the two bit patterns must have the same
length too, and two paths of the same byte length can still differ in bits.
`relocate.root_problem()` checks both lengths. A path with the same non-ASCII
characters in both roots (a home folder like `/Users/jörg`) works.

`relocate.py` replaces only a whole root path. A folder next to the worktree
can have a longer name that starts with the root, for example a local package
in `/wt/a lib` next to `/wt/a`. Its paths must stay. So the root must end
where a path can end: before `/`, a quote, a control byte (such as `\0` or a
newline), or at the end of the data. Any other byte can go on with a longer
name: a letter, a space, punctuation or a non-ASCII byte. In a `.pcm` file,
`relocate.py` reads the VBR6 number after the bit pattern and applies the same
rule. A number that is not a character means that the string has ended.

We measured what follows the root in a real build of the test package. In
bytes, it is only `/`, `\0` or `"`. In module files, it is only `/` or a number
that is not a character. So the rule replaces every root in that build. A root
before a space is not replaced. A space can end a path in a command line, but
SwiftPM quotes each argument, and we did not see this case.

One bare root can stay. A `.swiftmodule` file stores the `-working-directory`
argument as a blob, and LLVM fills a blob with `\0` up to a multiple of 4
bytes. If the root length is a multiple of 4, there is no `\0`, and the first
byte of the next record follows the root. We saw `h` there, in two
`.swiftmodule` files and their dSYMs. We found no harm: with the donor folder
deleted, the build skipped the unchanged files, the tests passed and lldb
evaluated a Swift expression.

Each `.pcm` file has a 20-byte signature that covers these paths, and the
files that import it store this signature. We do not change the signatures.
It is fine: every file in the module graph comes from the same donor build,
so the signatures still agree. Clang accepts the files (218 of 219 files of
the test app were reused; the new one is a new module).

Files are patched in place, and only the changed 4 KiB blocks are written.
After `cp -c` (an APFS clone), the unchanged blocks keep sharing disk space
with the donor.

### 2. The arguments hash

swift-driver writes one hash of its command line into each module's
`primary.priors`. If the next run has a different hash, the driver prints
"Incremental compilation has been disabled, because different arguments were
passed to the compiler" and compiles every file. The hash contains the root
path and `-package-name` (SwiftPM sets it from the folder name), so it always
changes in a new folder. The rule for the name has many cases: lowercase, `_`
for every odd character, and `_` for a leading digit (`wt.b` gives `wt_b`,
`12-ab` gives `_2_ab`). We do not compute it. We read it from the manifests.

The formula, from `BuildRecordArguments.computeHash` in swift-driver:

    SHA-256( concat( description(option)
                     for option in parsed command line
                     if the option affects an incremental build
                     and the option is not an input file ) )

`description` is the option's spelling, a space, and the shell-escaped
argument. A flag is only its spelling. Whether an option "affects an
incremental build" is a fact about each option. It is stored in the
swift-driver source (`Options.swift`), and we keep a copy as JSON.

One more fact is not in that code. The `swiftc` program is a front end. It
starts `swift-driver` with two extra options in front:
`-Xfrontend -new-driver-path -Xfrontend <path of swift-driver>`. They are part
of the hash. The open-source hash code does not show them. They are part of
the command line that the driver receives from `swiftc`. We found them by
looking at the exact string that the driver hashes. Reading the source and
trying other formulas did not find them.

When the file `primary.priors` was made with `-enable-incremental-file-hashing`,
it holds many other 64-digit hex strings (one SHA-256 per source file). So we
never look for "the" hash by its place. We look for the hash that we computed.

### 3. The real command lines of the new worktree

We need the command line that SwiftPM will use in the new folder, before the
first build. `swift build --print-manifest-job-graph` plans the build and
writes `.build/debug.yaml`. It compiles nothing and takes about 3 seconds.
The manifest holds the full command line of every compile command in a
`args: [...]` field, exactly as SwiftPM will run it.

We tried to catch the command lines with a `swiftc` wrapper (`SWIFT_EXEC`).
It does not work: SwiftPM finds its testing plug-in path relative to the
compiler, so the wrapper changes the command line (`-plugin-path` is missing).

### 4. File times

swift-driver records the file time of every source file. A new worktree has
new file times, so a normal restore would compile everything ("Scheduling
changed input"). There are two ways out. `nap` picks one by asking the
toolchain.

**With file hashing (Swift 6.3 and newer).** The flag
`-enable-incremental-file-hashing` makes the driver also record a SHA-256 of
each source file. When the time changed but the hash did not, the input counts
as unchanged ("May skip current input (identical hash)"). A file that changed
is always compiled.

**Without it (Swift 6.1 and 6.2; Xcode 16 is tested in CI).** `filetimes.sync`
gives each source file of the new worktree the file time of the donor's file,
but only if the two files have the same bytes. A file with other bytes keeps
its own time. That time is not the recorded one, so the driver sees the change
and compiles the file. Copying times blindly would be wrong, because a changed
file with an old time would be skipped and the build would use stale code.
Because we compare the bytes first, this cannot happen. The price is one read of
all source files in both worktrees.

(One case stays open with both ways: a changed file with the same file time as
the record. The driver trusts the time and skips the file. This is how the
driver works, with or without this tool.)

One more difference between versions: the build record is named after the
`swift-dependencies` entry of the output file map. Swift 6.3 calls it
`primary.priors`, and Swift 6.1 calls it `master.priors`.
`CompiledModule.record` in `compiled.py` reads the name from the map.

## The check that makes it safe

The check is in `compiled.py`, in `fix_hashes`. The same file has the class
`CompiledModule`: the name, the package name, the build record and the arguments
hash of one Swift module. `nap doctor` uses the same class, so the two cannot
disagree about the hash or the record. The check of the donor build uses it too,
so no command of nap reads the command line of a Swift module by itself.

For each module, `fix_hashes` computes two hashes:

- `mine`: the hash of the new command line.
- `theirs`: the hash of the new command line after we move it back to the old
  root path (root path and, in the modules of the root package,
  `-package-name`). The old `-package-name` comes from the manifest of the old
  folder.

If the build record holds `theirs`, the new command line is the old one in a
new folder. We replace `theirs` by `mine`. If it does not, something else
changed (a flag, a define, a dependency), and we leave the record alone.

We move `-package-name` only in the modules of the root package. A dependency
keeps the name that SwiftPM gives it in the new worktree. SwiftPM takes the
identity of a dependency from the folder name (a path) or from the name of the
repository (a URL). So a dependency with a new identity (for example
`../lib-two` in place of `../lib-one`) has another `-package-name`. It gets
`command line changed`, and the driver compiles the module in full. A
dependency with the same identity gets `patched`.

Why not move the name in every module? In edit mode, the identity can change
while the source paths stay the same. Example: the donor has a git dependency
in edit mode (`swift package edit lib-one --path P`), and the new worktree has
`.package(path: P)`. With the name moved back, the module looks unchanged, and
the driver skips it. After a change in that dependency, the build can fail. We
saw `cannot find 'core' in scope`, where one module of the dependency calls a
`package` function of another. We saw this on Swift 6.3.3 only (issue #33).

How we find the modules of the root package. The `PackageStructure` command in
the manifest lists the target folders of the root package: its inputs that end
in `/`. It also lists the output folders of prebuild plugins, for dependencies
too. These are in `.build`, so we ignore every source in `.build`. A module with
another `.swift` input in a listed folder belongs to the root package. One such
source is enough, because a root module can also have generated sources. We take
the `-package-name` of these modules as the name of the root package. Then we
move that name in every module that has it. This includes the runner of the
tests (`<Name>PackageTests`). It has only a generated source, and it has the
name of the root package. If the manifest has no `PackageStructure`, we move no
name. Then every module with a changed name is compiled in full. This is slow
but correct.

`tests/test_integration.py` checks the dependency cases with real builds. The
classes are `DependencyIdentity` (a path dependency) and `GitDependency` (a git
URL dependency, also in edit mode). A git dependency can also be at another
version in the new worktree (for example 1.0.0 and 1.1.0). Its identity and
source paths stay the same, so `fix_hashes` reports `patched`. This is safe: git
writes the changed files with new content and a new file time, so the driver
compiles them. We checked it by hand on Swift 6.3.3, with and without the
hashing flag. No test covers it, and we did not run it on 6.1.2.

**Known gaps.**

- A dependency can have the same `-package-name` as the root package. The
  folders `wt-b` and `wt_b` both give the name `wt_b`. Take such a dependency in
  edit mode in the donor, with the same source paths in the new worktree. We
  move its name, and the problem above comes back. This needs a name that is
  equal by chance and an edit mode dependency. We do not guard against it.
- A target with `path: "."` makes `PackageStructure` list the root folder
  itself. Then every module with a source under the root, but outside `.build`,
  counts as a root module. This includes a local dependency that lies inside the
  root.

A mistake in our options table can only make the two hashes differ from what
the driver computes. Then the driver sees a different hash in the end and
builds in full. It cannot make the driver skip something it should compile.

`nap doctor ROOT` checks the table against your toolchain: for every
module of a finished build, our hash must be in the build record.

## How a folder was built

`flags.py` answers this question for every command. `decide` joins the saved
settings with the flags and the `--no-tests` that the user gives. `build` and
`restore` both use it, so they cannot differ.

**The configuration comes from the flags.** `swift build` takes `-c release` as
a flag, and `nap.json` saves it with the others. A second value next to the
flags could contradict them. This happened: `nap new` looked for `debug.yaml` in
a donor with the saved flags `-c release`, and said that the build did not
exist. So `nap.json` has no field for the configuration, and only `trim` has the
option `--configuration`. A folder can hold a debug and a release build, and
both have binaries to delete.

**The toolchain decides the hashing flag.** The saved flags can come from another
toolchain. So `decide` adds the flag if the toolchain knows it, and removes it if
not. `build`, `test` and `restore` all ask `decide`. A flag that is there keeps its
place, because the order counts for the arguments hash.

**The flags say which build. The manifest says if a restore can use it.** nap can
use a module only if its command has `-incremental`. SwiftPM never writes that for
a release build, and not for Embedded Swift (we read this in the source of SwiftPM
6.1 and 6.3). The driver then compiles each module in full. So a release donor is
refused, with no rule for the word `release`.

## The checks before a restore

`check` in `donor.py` judges a donor and the folder that gets its build. `restore`, `new`
and `status` all use it. Before, each command had its own list of checks, in its
own order. A rule for symlinks then needed three fixes, one for each command, and
`status` showed no problem in cases where `restore` stopped. Now `PROBLEM` in `status`
means that `nap restore OLD NEW` would stop, and the words are the same.

The order is fixed:

1. OLD and NEW are the same folder. Then we check nothing else.
2. `.build` in OLD is a symlink, or it is missing.
3. In NEW, `.build` is a symlink or exists already, or NEW is not a folder.
4. The root paths do not fit.
5. OLD has no saved flags, and the user gave none.
6. The build in OLD: no manifest, no Swift module that compiles file by file (as
   in a release build), or no hashing flag.
7. The folders are on different volumes. This is only a warning.

**The paths come before the flags.** No build can solve a path problem. In the
other order, the error first asked for a full build, and only after it said that
the paths do not fit.

**The error shows all problems, but not their results.** Behind a `.build` link to
nothing, the flags and the manifest are missing too. The advice to build OLD again
would be wrong. So a problem in check 2 leaves out checks 5 and 6.

**Each finding has one effect.** `WRONG`: the restore cannot work, or it would
change the wrong folder. `SLOW`: the result is correct, but the next build compiles
too much. `NOTE`: the restore works. `--force` skips only `SLOW`, and this is
check 6.

**A problem ends with its next step.** An agent acts on these lines, so the skill
does not repeat the steps. It says only which steps an agent must not do: a change
of the donor, or a move of the worktree.

**`nap new` checks two times.** The first check runs before git changes, and it
leaves out checks 3 and 7, because NEW does not exist yet. Then `restore` checks
again. This is not a waste: the branch itself can hold a `.build` symlink. Both
checks use the same `Toolchain` object. It remembers if the toolchain knows the
hashing flag, so `swiftc` starts only once.

## A stopped restore

A clone that still has the paths of OLD looks like a finished build, but a build in
it fails: clang refuses the module files. Before, `restore` cloned to `NEW/.build`
directly, so a kill in the first two steps left such a folder.

Now `restore` clones and patches in a private folder in NEW, `.build-nap-*`, and then
renames the clone to `.build`. After a kill, NEW has no `.build`, or one with the right
paths and flags. A build in it compiles too much, but its result is right. The tests
kill a real restore at four steps.

The rename also needs no check for a `.build` that appears late. It fails if `.build`
is a symlink or a folder with files, and changes nothing there.

After a kill, the private folder can stay. It has a `.gitignore`, so nobody commits it.
`restore` does not delete an old one, because another restore could still use it.

## `build.db` is not restored

llbuild keeps a database of command signatures. The signatures contain the
root path, and we cannot patch them. So llbuild runs every command again on
the first build. That is cheap: the compile commands start swift-driver, and
the driver decides per file what to compile. The "Copying" commands copy
files again.

## C, C++ and Objective-C targets are not restored

Clang keeps no state between builds. The compile command holds the new root
path, so llbuild runs it, and clang compiles the file in full. Only Swift
modules skip unchanged files. We saw this in a package with one C target and
one Swift target: the build after a restore printed `Compiling CTiny c.c` and
skipped the Swift files.

## Why `trim` works

The linker writes a binary in full, and the layout shifts when a few objects
change. So a linked binary in a new worktree shares no disk block with the
donor's binary. In the test app, two binaries were 199 MiB of the 335 MiB
that a restored worktree needed. Linking both takes 2.2 s. So `trim` deletes
the output files of all link commands and lets the next build make them
again.

We expected the "Copying" outputs (resources, a static library) to cost
about 19 MiB. They cost nothing: SwiftPM copies them as APFS clones.

## Things that do not work

- **A symlink as a stable root.** SwiftPM resolves symlinks, so the build
  sees the real path again.
- **`-file-prefix-map` flags.** They make the Clang module cache folder name
  depend on the root path. The names then change length, and almost no block
  is shared.
- **Roots of different length.** Offsets in `.pcm`, `.swiftmodule` and Mach-O
  files would move. This includes roots that have the same byte length but
  differ at a non-ASCII character: the bit patterns in `.pcm` files differ in
  length.
- **A symlink as `.build`.** `cp` copies the link. The new worktree then shares
  the build folder of the donor, and `relocate` would patch the donor.
- **Copying file times** from the donor. It hides real changes (see above).

## How we measured disk use

`df` on the main volume is useless: other programs write to it at the same
time. We make a sparse disk image with its own APFS volume, put the worktrees
on it, and read `df -k` of that volume after each step:

    hdiutil create -size 4g -type SPARSE -fs APFS -volname wtm wtm
    hdiutil attach wtm.sparseimage        # mounts at /Volumes/wtm
    ...
    hdiutil detach /Volumes/wtm

A clone of a 770 MiB build folder cost 1.2 MiB. Patching the root path cost
87 MiB right after the patch. After the first build, some patched files are
written again, and the total is 335 MiB.

## Cargo projects

The modules in `nap/cargo` do the same for a cargo project: they clone the
build of a donor and make it valid in the new worktree. A cargo build folder
needs other steps than a SwiftPM one, and nap changes no byte in its files. We
read the source of cargo 1.100 for this section, and we checked the claims with
real builds.

### What stays, and what cargo compiles again

**The dependencies stay.** cargo keeps the sources of a package from a registry
or a git URL in `CARGO_HOME`, and it never looks for changes there. The name of
the output folder is a hash of the version, the features, the profile and the
compiler. The path of the worktree is not in it. So a clone is valid in each
worktree, and the paths can have any length.

**The repository's own packages go.** `restore` deletes their compiled files in
the clone. cargo would accept these files, and that can be wrong for two reasons:

1. **They can hold the path of the donor.** `env!("CARGO_MANIFEST_DIR")` puts a
   path into the program, and an integration test finds the program that it
   starts through `CARGO_BIN_EXE_<name>`. cargo sets these variables itself, so
   it does not check them for a change. In our first try with a real project, the
   tests in the new worktree started the program of the donor.
2. **A change can look old.** cargo compares the time of each source file with
   the time of the last build. A worktree can be older than the build of the
   donor. Then cargo does not see a changed file in it. In our test, cargo had
   nothing to do, and the program printed the old text.

An own package is a package without a `source` in `Cargo.lock`. We read the
`Cargo.lock` of both worktrees. A dependency of the donor can be an own package
in the new worktree.

**`cargo vendor` is refused.** There the dependencies are files in the worktree,
so they have the second problem too. If cargo compiled them again, nothing would
be left to reuse.

### The incremental data

rustc compiles the own packages again, but most of the work can come from the
donor. rustc keeps this work in the folder `incremental`. It drops all of it if
an option of the compiler is different from the last time. Two options hold the
path of the worktree: the folder where rustc starts, and `--out-dir`. So a new
worktree could never use the data of the donor.

`nap-rustc` is a small script. cargo starts it in place of rustc, because the
setting `build.rustc-wrapper` names it. It makes both options equal in each
worktree: `--out-dir` gets a relative path, and `-Zremap-cwd-prefix=.` tells
rustc to write `.` for the folder where it starts.

- **It changes only the crates of the worktree.** For these crates, cargo starts
  rustc in the root of the workspace. For all others, it starts rustc in the
  folder of the package. Only the root holds the output folder. So the script
  changes a call only if `--out-dir` is inside the current folder. Every other
  call goes to rustc as it is.
- **The option is unstable.** Stable rustc accepts it only with
  `RUSTC_BOOTSTRAP=1`. This variable would also allow unstable language
  features, so the script adds `-Zallow-features=`, and then none is allowed. A
  project that sets `RUSTC_BOOTSTRAP=1` itself keeps its features. If the
  variable names single crates, the script changes nothing. If a new Rust version
  removes the option, the build stops with an error that names it.
- **The program of an integration test gets no incremental data.** Each file in
  `tests` becomes a program of its own. In a project with 100 of them and full debug
  info, rustc kept 26 to 28 MiB for each program, so about 2.7 GiB for all. This saved
  only 0.6 s of CPU time for each program after an edit. clippy and `cargo check` keep
  their data. There, it is only 2.5 MiB for each test. Without it, clippy needed 37 s
  of CPU time after an edit, and not 27 s.
- **The script reads only the first options.** cargo 1.100 names the folder of each
  dependency, so a call can have 800 words. To read them all cost 10 ms for each call.
- **The stable option does not help.** `--remap-path-prefix=/the/worktree=.` holds
  the path itself. rustc then says "completely ignoring cache because of
  differing commandline arguments".
- **cargo does not see a new wrapper.** It compiles nothing again, so the old
  incremental data would stay, and no other worktree can use it. `nap.json` says
  if the last build used the wrapper. If it did not, `nap build` deletes the
  compiled files of the own packages one time.

Without the wrapper, `restore` works too. It warns, because the first build in
the new worktree then compiles the own packages in full.

### Locks

cargo locks a file in the profile folder while it builds: `.cargo-lock`, and from
1.100 also `.cargo-build-lock`. nap takes the same locks. The clone takes them as
a reader. So many restores can run at the same time, but a restore waits for a
build in the donor. `trim` takes them as a writer. `nap build` runs more than one
cargo command and then compresses the files. So it also locks the folder of the
donor for all of that time.

nap holds no lock while it waits for another one. So two commands never wait for
each other, and a donor of a cargo project needs no lock file of its own.

### The clone appears when it is ready

`restore` works in a private folder, `NEW/.target-nap-*`, and moves the result to
`NEW/target` at the end, as for Swift (see "A stopped restore"). Before that, the
clone still has the own packages of the donor, and they give the wrong results from
above. So no cargo command may see it.

We clone only what the next build needs: `build` and `incremental`, and for cargo
before 1.100 also `deps` and `.fingerprint`. Finished programs and `doc` are left
out.

### Why `trim` works

cargo looks at the time of a compiled file, not at its bytes. So nap can make the
files smaller, and cargo compiles nothing afterwards.

1. **Incremental data.** rustc makes it again after the next edit.
2. **Unused object files.** On macOS, the debug info of a program stays in its
   object files, and the program has a list of them. Each edit gives some object
   files a new name. cargo 1.100 and older do not delete the old ones. The fix is
   [cargo 17675](https://github.com/rust-lang/cargo/pull/17675). `trim` reads the
   lists with `nm -ap` and deletes the files that no program names.
3. **Compression.** APFS can store a file in a compressed form. Every program
   still reads the normal bytes. `ditto --hfsCompression` writes such a copy. nap
   gives it the time and the mode of the old file, and moves it to the old place.
   When rustc writes the file again, it is a normal file.

**A file that another worktree shares stays as it is.** Its blocks would stay for
the other worktree, and the compressed copy would come on top. So the donor must
be small before the first restore, and `nap build` compresses it at once.

**Hard links and clones in one build count as one file.** On macOS, cargo clones a
finished program to `target/debug`. APFS then says for both files that they have
no data of their own. Our first count missed 94 MiB in this way.

**The freed size can be too high.** APFS does not say if a compressed file is
shared. In a new worktree, the incremental data of the donor is such a file, and
`trim` counts it. In our measurement the error was 1%.

### When a worktree is idle

`trim-idle` looks for the newest file that cargo or rustc wrote in `target`. Its age is
the time since the last build. No other program has to tell nap anything, so this also
works for a worktree that nap did not make.

**A new worktree is not idle.** `restore` keeps the file times of the donor, and it makes
the profile folder (`target/debug`) after the last of these files. So if no file is newer
than that folder, cargo has not built there. Such a worktree has almost no data of its own.
A full trim would only delete its incremental data, and make its first build slow. The time
of `target` itself does not work: `restore` makes it first, and then waits for a build in
the donor.

**nap can see most donors.** `nap build` writes `target/nap.json`, and `restore` copies the
file with its old time. So it is newer than the profile folder only where `nap build` ran.
`trim-idle` skips all these worktrees, so a second donor or a wrong DONOR does no harm. A
donor that was built with plain cargo has no such mark. For it, the user must name DONOR.

**We hold the locks of cargo while we look.** Then no build can start between the look
and the trim. `trim-idle` never waits for a lock. If a build has it, the worktree is in use.

**`target/nap-idle.json` says what is done.** It holds the time of the last build and the
kind of the trim. Some files do not get smaller, and without this file each run would
compress them again. After a full trim, we look for the newest file again, because it can
be in the incremental data that is gone. If some files failed, we do not write it, so the
next run tries them again.

**After 24 hours, the incremental data goes too.** Our goal is to save 80% against plain
cargo, with the donor included. With 3 worktrees, the first trim saves 69% and 74% in our
two projects. Only the full trim reaches the goal, with 83% and 80%. The price is one slow
build after the next edit, about 35 s more in the smaller project. 24 hours means "not used
today". We did not measure other times.

**On a full disk, the incremental data goes at once.** `ditto` writes the compressed copy
before nap deletes the file. In our test on a volume with no free space, the trim that
keeps the incremental data failed at its first step. The full one worked, because it
deletes first. So with less than 1 GiB free, `trim-idle` does the full trim.

### Known gaps

- **A dependency that uses its output folder later.** A dependency can keep the
  path of its output folder in the compiled crate, for example to read a file
  there at run time. In a new worktree, this is the folder of the donor. A build
  script can also print such a path for cargo. cargo corrects it if it is the
  folder of the same package, but not if it belongs to another one. We looked for
  such paths in a project with 366 packages and found no case that is wrong.
- **Another build folder.** nap needs `target` in the project. It does not know
  `build.target-dir`, `build.build-dir` or `CARGO_TARGET_DIR`.
- **Versions.** We tested only cargo 1.100.1. It can also make the folders of the
  older versions (with a variable that is meant for this), and the tests use both.
