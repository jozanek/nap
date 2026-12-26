"""Copy file times for toolchains without file hashing.

swift-driver records the file time of every source file. A new worktree has
new file times, so the driver would compile every file again. Newer drivers
(Swift 6.3, flag `-enable-incremental-file-hashing`) compare file contents
instead. Older drivers (Swift 6.1 and 6.2) do not, so we do this:

For every file that has the same bytes in the donor and in the new worktree,
the new file gets the file time of the donor file. A file that is different
keeps its own file time, which is not the recorded one, so the driver always
sees the change and compiles it.

Only files with equal bytes get the old time, so a changed file cannot be
skipped by mistake.
"""
import filecmp
import os

SKIP = (".build", ".git")


def sync(donor_root, new_root):
    """Return a dict with the counts of files: copied, already equal, different, only in the donor."""
    counts = {"copied": 0, "same time": 0, "different": 0, "missing": 0}
    for dirpath, dirs, names in os.walk(donor_root, followlinks=False):
        dirs[:] = [d for d in dirs if d not in SKIP]
        for name in names:
            donor_file = os.path.join(dirpath, name)
            new_file = os.path.join(new_root, os.path.relpath(donor_file, donor_root))
            if os.path.islink(donor_file):
                continue
            if not os.path.isfile(new_file) or os.path.islink(new_file):
                counts["missing"] += 1
                continue
            a, b = os.stat(donor_file), os.stat(new_file)
            if a.st_size != b.st_size or not filecmp.cmp(donor_file, new_file, shallow=False):
                counts["different"] += 1
            elif a.st_mtime_ns == b.st_mtime_ns:
                counts["same time"] += 1
            else:
                os.utime(new_file, ns=(a.st_atime_ns, a.st_mtime_ns))
                counts["copied"] += 1
    return counts
