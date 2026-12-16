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

    def test_a_non_ascii_byte_is_a_64_bit_number(self):
        # Measured in a real .pcm file: clang stores the byte 0xC3 of "é" as the number
        # 0xffffffffffffffc3, because a `char` is signed. That is 13 chunks of 6 bits.
        bits = relocate.vbr6_bits("é")
        self.assertEqual(len(bits), 2 * 13 * 6)
        first_chunk = sum(b << k for k, b in enumerate(bits[:6]))
        self.assertEqual(first_chunk, 0xC3 & 31 | 32)  # the low 5 bits, and "more follows"
        last_chunk = sum(b << k for k, b in enumerate(bits[72:78]))
        self.assertEqual(last_chunk, 15)  # the top 4 bits of the number, and "no more"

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


class RootProblem(unittest.TestCase):
    def test_same_bytes_is_fine(self):
        self.assertIsNone(relocate.root_problem("/x/wa", "/x/wb"))

    def test_different_length_is_a_problem(self):
        self.assertIn("differ in length", relocate.root_problem("/x/wa", "/x/wbb"))

    def test_same_characters_but_different_bytes_is_a_problem(self):
        # "é" has 2 bytes in UTF-8. Both paths have 5 characters, but 6 and 5 bytes.
        self.assertIn("6 and 5 bytes", relocate.root_problem("/x/wé", "/x/wb"))

    def test_same_bytes_but_different_bit_length_is_a_problem(self):
        # Both paths have 6 bytes. A module file stores the 2 bytes of "é" in more bits
        # than the 2 letters "bb", so the bit patterns have different sizes.
        self.assertIn("bit", relocate.root_problem("/x/wé", "/x/wbb"))

    def test_the_same_non_ascii_characters_in_both_paths_are_fine(self):
        self.assertIsNone(relocate.root_problem("/Users/jörg/wt-a", "/Users/jörg/wt-b"))

    def test_other_non_ascii_characters_of_the_same_size_are_fine(self):
        self.assertIsNone(relocate.root_problem("/x/wé", "/x/wü"))


class Relocate(unittest.TestCase):
    def test_different_length_is_refused(self):
        with self.assertRaises(ValueError):
            relocate.relocate(tempfile.mkdtemp(), "/x/wa", "/x/wbb")

    def test_same_characters_but_different_bytes_is_refused_and_nothing_is_written(self):
        root = tempfile.mkdtemp()
        path = os.path.join(root, "f.d")
        write(path, "/x/wé/a.swift /x/wé/b.swift".encode())
        with self.assertRaises(ValueError):
            relocate.relocate(root, "/x/wé", "/x/wb")
        self.assertEqual(read(path), "/x/wé/a.swift /x/wé/b.swift".encode())

    def test_other_bit_length_is_refused_and_nothing_is_written(self):
        root = tempfile.mkdtemp()
        path = os.path.join(root, "m.pcm")
        buf = bytearray(100)
        relocate.set_bits(buf, 21, relocate.vbr6_bits("/x/wé"))
        write(path, bytes(buf))
        with self.assertRaises(ValueError):
            relocate.relocate(root, "/x/wé", "/x/wbb")
        self.assertEqual(read(path), bytes(buf))

    def test_non_ascii_roots_are_replaced_in_bytes_and_in_bits(self):
        root = tempfile.mkdtemp()
        text = os.path.join(root, "f.d")
        write(text, "/x/wé/a.swift /x/wé/b.swift".encode())
        module = os.path.join(root, "m.pcm")
        buf = bytearray(300)
        relocate.set_bits(buf, 21, relocate.vbr6_bits("/x/wé"))
        write(module, bytes(buf))
        stats = relocate.relocate(root, "/x/wé", "/x/wü")
        self.assertEqual((stats["byte replacements"], stats["bit replacements"]), (2, 1))
        self.assertEqual(read(text), "/x/wü/a.swift /x/wü/b.swift".encode())
        self.assertEqual(relocate.find_bits(read(module), relocate.vbr6_bits("/x/wü"), 300), [21])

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
