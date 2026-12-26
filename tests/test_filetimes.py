import os
import tempfile
import unittest

from nap.swift import filetimes

from .util import read, write

OLD_NS = 1_000_000_000_000_000_000
NEW_NS = 1_700_000_000_000_000_000


def put(root, rel, data, mtime_ns):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write(path, data)
    os.utime(path, ns=(mtime_ns, mtime_ns))
    return path


class Sync(unittest.TestCase):
    def setUp(self):
        base = os.path.realpath(tempfile.mkdtemp())
        self.donor = os.path.join(base, "wt-a")
        self.new = os.path.join(base, "wt-b")

    def mtime(self, rel):
        return os.stat(os.path.join(self.new, rel)).st_mtime_ns

    def test_equal_file_gets_the_donor_time(self):
        put(self.donor, "Sources/A.swift", b"let a = 1\n", OLD_NS)
        put(self.new, "Sources/A.swift", b"let a = 1\n", NEW_NS)
        counts = filetimes.sync(self.donor, self.new)
        self.assertEqual(counts["copied"], 1)
        self.assertEqual(self.mtime("Sources/A.swift"), OLD_NS)

    def test_changed_file_keeps_its_own_time(self):
        put(self.donor, "Sources/B.swift", b"let b = 1\n", OLD_NS)
        put(self.new, "Sources/B.swift", b"let b = 2\n", NEW_NS)  # same size, other bytes
        counts = filetimes.sync(self.donor, self.new)
        self.assertEqual(counts["different"], 1)
        self.assertEqual(self.mtime("Sources/B.swift"), NEW_NS)

    def test_file_with_another_size_keeps_its_own_time(self):
        put(self.donor, "C.swift", b"short", OLD_NS)
        put(self.new, "C.swift", b"much longer text", NEW_NS)
        filetimes.sync(self.donor, self.new)
        self.assertEqual(self.mtime("C.swift"), NEW_NS)

    def test_file_only_in_the_donor_is_counted(self):
        put(self.donor, "Gone.swift", b"x", OLD_NS)
        os.makedirs(self.new)
        self.assertEqual(filetimes.sync(self.donor, self.new)["missing"], 1)

    def test_build_and_git_folders_are_left_alone(self):
        put(self.donor, ".build/x.o", b"same", OLD_NS)
        put(self.new, ".build/x.o", b"same", NEW_NS)
        put(self.donor, ".git/HEAD", b"same", OLD_NS)
        put(self.new, ".git/HEAD", b"same", NEW_NS)
        put(self.donor, "localPackages/P/.build/y.o", b"same", OLD_NS)
        put(self.new, "localPackages/P/.build/y.o", b"same", NEW_NS)
        counts = filetimes.sync(self.donor, self.new)
        self.assertEqual(sum(counts.values()), 0)
        self.assertEqual(self.mtime(".build/x.o"), NEW_NS)
        self.assertEqual(self.mtime(".git/HEAD"), NEW_NS)
        self.assertEqual(self.mtime("localPackages/P/.build/y.o"), NEW_NS)

    def test_content_is_not_changed(self):
        put(self.donor, "A.swift", b"same", OLD_NS)
        put(self.new, "A.swift", b"same", NEW_NS)
        filetimes.sync(self.donor, self.new)
        self.assertEqual(read(os.path.join(self.new, "A.swift")), b"same")


if __name__ == "__main__":
    unittest.main()
