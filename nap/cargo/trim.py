"""Make the build folder of a cargo project small. cargo sees no change, so it compiles nothing.

Steps:
1. Delete the incremental data. Only the next build after an edit gets slower.
2. Delete the object files that no program uses. cargo 1.100 and older leave them
   behind after each build. A debugger finds the other ones through the program.
3. Compress the large files that no other worktree shares. Their bytes stay equal.

For a donor, and for a worktree that you still work in, leave out step 1
(`keep_incremental`). `idle.py` does this for all worktrees of a repository.
"""
import collections
import concurrent.futures
import os
import re
import shutil
import stat
import subprocess
from typing import List, NamedTuple, Optional, Tuple

from . import apfs, project

MIN_SIZE = 64 * 1024  # a smaller file is not worth the time
JOBS = max(1, (os.cpu_count() or 2) // 2)
TEMPORARY = ".nap-trim"


class Saving(NamedTuple):
    what: str
    before: int  # bytes on the disk
    after: Optional[int]  # None: a dry run cannot tell


class _Data(NamedTuple):
    """Some data on the disk, and all files of the build that hold it: hard links and clones."""

    files: List[Tuple[os.stat_result, List[str]]]  # for each clone its `lstat` and its hard links
    size: int  # the bytes that the disk gets back when all these files are deleted

    @property
    def paths(self):
        return [path for _, links in self.files for path in links]


def trim(root, keep_incremental=False, dry_run=False, log=print):
    """Trim the build of ROOT. Return one Saving for each step."""
    target = os.path.join(os.path.realpath(root), project.TARGET)
    if not project.profiles(target):
        raise project.CargoError("There is no cargo build in %s." % target)
    with project.locked(project.cargo_locks(target), exclusive=True, log=log):
        savings, problem = trim_locked(target, keep_incremental, dry_run)
    if problem:
        log("warning: " + problem)
    return savings


def trim_locked(target, keep_incremental, dry_run):
    """The work of `trim`, for a caller that holds the locks of the folder TARGET as a writer.

    Return the savings, and a text if an error kept some files as they are (else None).
    """
    profiles = project.profiles(target)
    savings = []
    data = _scan(profiles)
    if not keep_incremental:
        saving, data = _delete_incremental(profiles, data, dry_run)
        savings.append(saving)
    saving, data = _delete_unused_objects(data, dry_run)
    savings.append(saving)
    saving, problem = _compress(data, target, dry_run)
    savings.append(saving)
    return savings, problem


def freed(savings):
    """The bytes that the disk got back. After a dry run, this is without the compression."""
    return sum(before - after for _, before, after in savings if after is not None)


def freed_text(size, dry_run):
    """Tell a person about SIZE, the bytes from `freed`."""
    return ("at least %.1f MiB would be freed" if dry_run else "%.1f MiB freed") % (size / 2**20)


def report(savings, dry_run=False):
    """The lines that tell a person what `trim` did."""
    lines = []
    for what, before, after in savings:
        now = "?" if after is None else "%.1f" % (after / 2**20)
        lines.append("%-20s %8.1f MiB -> %s MiB" % (what, before / 2**20, now))
    lines.append(freed_text(freed(savings), dry_run))
    return lines


def _scan(profiles):
    inodes = {}
    for profile in profiles:
        for path in cargo_files(profile):
            st = os.lstat(path)
            if stat.S_ISREG(st.st_mode) and st.st_size:
                inodes.setdefault(st.st_ino, (st, []))[1].append(path)
    data, clones = [], collections.defaultdict(list)
    for st, links in inodes.values():
        if apfs.is_compressed(st):
            data.append(_Data([(st, links)], st.st_blocks * 512))
        else:
            sharing = apfs.sharing(links[0])
            clones[sharing.clone_id].append((st, links, sharing))
    for group in clones.values():
        # On macOS, cargo clones a program from its build folder to `target/debug`. Then
        # neither of the two files has private data, but together they can hold all of it.
        only_ours = 1 < len(group) == group[0][2].clones
        size = group[0][0].st_blocks * 512 if only_ours else sum(sharing.private for _, _, sharing in group)
        data.append(_Data([(st, links) for st, links, _ in group], size))
    return data


def cargo_files(profile):
    """The files in the folder PROFILE that cargo and rustc write."""
    with os.scandir(profile) as entries:
        yield from [entry.path for entry in entries if entry.is_file(follow_symlinks=False)]
    for name in ("build", "deps", "examples", "incremental"):
        for folder, _, names in os.walk(os.path.join(profile, name)):
            yield from (os.path.join(folder, n) for n in names)


def _delete_incremental(profiles, data, dry_run):
    """Return the Saving and the data that is left."""
    folders = [os.path.join(profile, "incremental") for profile in profiles]
    inside = tuple(folder + os.sep for folder in folders)
    size, left = 0, []
    for item in data:
        files = [(st, [path for path in links if not path.startswith(inside)]) for st, links in item.files]
        files = [(st, links) for st, links in files if links]
        if files:
            left.append(_Data(files, item.size))
        else:
            size += item.size
    if not dry_run:
        for folder in folders:
            shutil.rmtree(folder, ignore_errors=True)
    return Saving("incremental data", size, 0), left


def _delete_unused_objects(data, dry_run):
    """Return the Saving and the data that is left."""
    objects = [item for item in data if all(path.endswith(".rcgu.o") for path in item.paths)]
    used = _objects_of_programs(data) if objects else set()
    unused = [item for item in objects if not used.intersection(map(os.path.basename, item.paths))]
    if not dry_run:
        for item in unused:
            for path in item.paths:
                os.remove(path)
    gone = set(map(id, unused))
    return Saving("unused object files", sum(item.size for item in unused), 0), [i for i in data if id(i) not in gone]


def _objects_of_programs(data):
    """The file names of the objects that a debugger needs. Each program has a list of them, its debug map."""
    programs = [links[0] for item in data for st, links in item.files[:1] if st.st_mode & stat.S_IXUSR]

    def debug_map(program):
        r = subprocess.run(["nm", "-ap", program], capture_output=True, text=True, errors="replace")
        return re.findall(r" OSO (.*)$", r.stdout, re.M)

    with concurrent.futures.ThreadPoolExecutor(JOBS) as pool:
        return {os.path.basename(path) for paths in pool.map(debug_map, programs) for path in paths}


def _compress(data, target, dry_run):
    """Return the Saving, and a text if an error kept some files as they are (else None)."""
    todo = [item for item in data if item.size >= MIN_SIZE and not apfs.is_compressed(item.files[0][0])]
    before = sum(item.size for item in todo)
    if dry_run:
        return Saving("compressed files", before, None), None
    # A killed trim leaves this folder. We have the lock, so no other trim uses it.
    temporary = os.path.join(target, TEMPORARY)
    shutil.rmtree(temporary, ignore_errors=True)
    os.mkdir(temporary)
    errors = []

    def job(number, item):
        try:
            return _compress_one(item, os.path.join(temporary, str(number)))
        except OSError as e:
            errors.append(e)
            return item.size

    try:
        with concurrent.futures.ThreadPoolExecutor(JOBS) as pool:
            after = sum(pool.map(job, range(len(todo)), todo))
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
    problem = "%d files stay as they are. The first error: %s" % (len(errors), errors[0]) if errors else None
    return Saving("compressed files", before, after), problem


def _compress_one(item, copy):
    """Compress the data of ITEM with the help of the new file COPY. Return the new size."""
    apfs.compress(item.paths[0], copy)
    size = os.lstat(copy).st_blocks * 512
    if size >= item.size or any(_changed(st, links[0]) for st, links in item.files):
        os.remove(copy)
        return item.size
    for number, (st, links) in enumerate(item.files):
        new = "%s-%d" % (copy, number)
        apfs.clone(copy, new)
        os.chmod(new, stat.S_IMODE(st.st_mode))
        os.utime(new, ns=(st.st_atime_ns, st.st_mtime_ns))
        for link in links[1:]:
            os.link(new, new + "-link")
            os.rename(new + "-link", link)
        os.rename(new, links[0])
    os.remove(copy)
    return size


def _changed(st, path):
    """Did a program write to PATH after we made ST?"""
    now = os.lstat(path)
    return (now.st_ino, now.st_size, now.st_mtime_ns) != (st.st_ino, st.st_size, st.st_mtime_ns)
