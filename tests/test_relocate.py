import os
import tempfile
import unittest

from nap import relocate

from .util import read, write


class Vbr6(unittest.TestCase):
    def test_small_characters_use_six_bits(self):
        # 'a' is 97: the low 5 bits with a continue bit, then the rest. Two chunks of 6 bits.
        self.assertEqual(len(relocate.vbr6_bits("a")), 12)

    def test_ascii_text_has_two_chunks_per_letter(self):
        self.assertEqual(len(relocate.vbr6_bits("abc")), 36)

    def test_patch_unaligned_bit_string(self):
        old, new = "/x/wa", "/x/wb"
        old_bits, new_bits = relocate.vbr6_bits(old), relocate.vbr6_bits(new)
        buf = bytearray(64)
        relocate.set_bits(buf, 13, old_bits)  # not on a byte border
        self.assertEqual(relocate.find_bits(bytes(buf), old_bits, 64), [13])
        relocate.set_bits(buf, 13, new_bits)
        self.assertEqual(relocate.find_bits(bytes(buf), new_bits, 64), [13])
        self.assertEqual(relocate.find_bits(bytes(buf), old_bits, 64), [])


class PatchFile(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def file(self, name, data):
        path = os.path.join(self.dir, name)
        write(path, data)
        return path

    def test_byte_replace(self):
        path = self.file("a.txt", b"/x/wa/one /x/wa/two")
        self.assertEqual(relocate.patch_file(path, b"/x/wa", b"/x/wb", [], [], 0), (2, 0))
        self.assertEqual(read(path), b"/x/wb/one /x/wb/two")

    def test_a_longer_name_that_starts_with_the_root_is_not_touched(self):
        path = self.file("a.txt", b"/x/wa/one /x/wab/two /x/wa")
        relocate.patch_file(path, b"/x/wa", b"/x/wb", [], [], 0)
        self.assertEqual(read(path), b"/x/wb/one /x/wab/two /x/wb")

    def test_bit_replace_in_header(self):
        old, new = "/x/wa", "/x/wb"
        buf = bytearray(100)
        relocate.set_bits(buf, 21, relocate.vbr6_bits(old))
        path = self.file("m.pcm", bytes(buf))
        counts = relocate.patch_file(path, old.encode(), new.encode(), relocate.vbr6_bits(old), relocate.vbr6_bits(new), 100)
        self.assertEqual(counts, (0, 1))
        self.assertEqual(relocate.find_bits(read(path), relocate.vbr6_bits(new), 100), [21])

    def test_untouched_file_is_not_written(self):
        path = self.file("a.txt", b"nothing here")
        before = os.stat(path).st_mtime_ns
        self.assertEqual(relocate.patch_file(path, b"/x/wa", b"/x/wb", [], [], 0), (0, 0))
        self.assertEqual(os.stat(path).st_mtime_ns, before)


class Relocate(unittest.TestCase):
    def test_different_length_is_refused(self):
        with self.assertRaises(ValueError):
            relocate.relocate(tempfile.mkdtemp(), "/x/wa", "/x/wbb")

    def test_walks_the_tree_and_keeps_mtime(self):
        root = tempfile.mkdtemp()
        os.makedirs(os.path.join(root, "sub"))
        path = os.path.join(root, "sub", "f.d")
        write(path, b"/x/wa/a.swift")
        os.utime(path, ns=(1_000_000_000, 1_000_000_000))
        stats = relocate.relocate(root, "/x/wa", "/x/wb")
        self.assertEqual(stats["patched"], 1)
        self.assertEqual(read(path), b"/x/wb/a.swift")
        self.assertEqual(os.stat(path).st_mtime_ns, 1_000_000_000)


if __name__ == "__main__":
    unittest.main()
