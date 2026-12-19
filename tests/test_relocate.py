import os
import shutil
import stat
import tempfile
import unittest
from unittest import mock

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

    def test_vbr6_char_reads_back_the_first_byte(self):
        for text in ["a", "/", "\x03", "é"]:
            buf = bytearray(40)
            relocate.set_bits(buf, 5, relocate.vbr6_bits(text))
            self.assertEqual(relocate.vbr6_char(bytes(buf), 5), os.fsencode(text)[0], text)

    def test_vbr6_char_of_a_number_that_is_no_character_is_none(self):
        buf = bytearray(4)
        chunks = (8 | 32, 6)  # the number 200 = 8 + 6 * 32: not ASCII, and not a byte that clang stores
        relocate.set_bits(buf, 0, [(c >> k) & 1 for c in chunks for k in range(6)])
        self.assertIsNone(relocate.vbr6_char(bytes(buf), 0))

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

    def test_a_sibling_whose_name_goes_on_with_a_space_punctuation_or_non_ascii_is_not_touched(self):
        # The last one is from a make dependency file (`.d`), which writes a space as "\ ".
        siblings = "/x/wa copy/a|/x/wa+1/b|/x/wa(2)/c|/x/waé/d|/x/wa\\ e/f".encode()
        path = self.file("a.d", siblings)
        self.assertEqual(relocate.patch_file(path, b"/x/wa", b"/x/wb", [], [], 0), (0, 0))
        self.assertEqual(read(path), siblings)

    def test_the_root_ends_at_a_slash_a_quote_a_control_byte_or_the_end(self):
        path = self.file("a.json", b'"/x/wa" \'/x/wa\' /x/wa/a /x/wa\x00/x/wa\n/x/wa')
        self.assertEqual(relocate.patch_file(path, b"/x/wa", b"/x/wb", [], [], 0), (6, 0))
        self.assertEqual(read(path), b'"/x/wb" \'/x/wb\' /x/wb/a /x/wb\x00/x/wb\n/x/wb')

    def test_the_root_also_ends_at_a_tab_a_return_or_a_delete_byte(self):
        path = self.file("a.d", b"/x/wa\t/x/wa\r/x/wa\x7f")
        self.assertEqual(relocate.patch_file(path, b"/x/wa", b"/x/wb", [], [], 0), (3, 0))
        self.assertEqual(read(path), b"/x/wb\t/x/wb\r/x/wb\x7f")

    def test_a_dot_in_the_old_root_matches_only_a_dot(self):
        path = self.file("a.txt", b"/x/wXa/one /x/w.a/two")
        self.assertEqual(relocate.patch_file(path, b"/x/w.a", b"/x/wbb", [], [], 0), (1, 0))
        self.assertEqual(read(path), b"/x/wXa/one /x/wbb/two")

    def test_a_backslash_in_the_new_root_is_written_as_it_is(self):
        # As a template of a regular expression, `\n` would become a newline.
        path = self.file("a.txt", b"/x/wab/one")
        self.assertEqual(relocate.patch_file(path, b"/x/wab", b"/x/w\\n", [], [], 0), (1, 0))
        self.assertEqual(read(path), b"/x/w\\n/one")

    def test_bit_replace_in_header(self):
        old, new = "/x/wa", "/x/wb"
        buf = bytearray(100)
        relocate.set_bits(buf, 21, relocate.vbr6_bits(old))
        path = self.file("m.pcm", bytes(buf))
        counts = relocate.patch_file(path, old.encode(), new.encode(), relocate.vbr6_bits(old), relocate.vbr6_bits(new), 100)
        self.assertEqual(counts, (0, 1))
        self.assertEqual(relocate.find_bits(read(path), relocate.vbr6_bits(new), 100), [21])

    def test_bit_replace_skips_a_sibling_path(self):
        old, new = "/x/wa", "/x/wb"
        old_bits, new_bits = relocate.vbr6_bits(old), relocate.vbr6_bits(new)
        buf = bytearray(200)
        offsets = []
        offset = 21
        for text in ["/x/wa/q", "/x/wa", "/x/wa2/q", "/x/wa q", "/x/waé"]:
            # In a real module file, the next record follows a string. Its first 6 bits read as the value 3.
            bits = relocate.vbr6_bits(text) + relocate.vbr6_bits("\x03")
            relocate.set_bits(buf, offset, bits)
            offsets.append(offset)
            offset += len(bits) + 7
        path = self.file("m.pcm", bytes(buf))
        self.assertEqual(relocate.patch_file(path, old.encode(), new.encode(), old_bits, new_bits, 200), (0, 2))
        self.assertEqual(relocate.find_bits(read(path), new_bits, 200), offsets[:2])
        self.assertEqual(relocate.find_bits(read(path), old_bits, 200), offsets[2:])

    def test_bit_replace_at_the_end_of_the_file(self):
        old, new = "/x/wa", "/x/wb"
        old_bits, new_bits = relocate.vbr6_bits(old), relocate.vbr6_bits(new)
        buf = bytearray(11)  # 88 bits: the root takes bits 24 to 83, and 4 bits are left
        relocate.set_bits(buf, 24, old_bits)
        path = self.file("m.pcm", bytes(buf))
        self.assertEqual(relocate.patch_file(path, old.encode(), new.encode(), old_bits, new_bits, 11), (0, 1))
        self.assertEqual(relocate.find_bits(read(path), new_bits, 11), [24])

    def test_patterns_of_different_byte_length_are_refused_and_the_file_is_unchanged(self):
        path = self.file("a.txt", b"/x/wa/one")
        with self.assertRaises(ValueError):
            relocate.patch_file(path, b"/x/wa", b"/x/wbb", [], [], 0)
        self.assertEqual(read(path), b"/x/wa/one")

    def test_bit_patterns_of_different_length_are_refused_and_the_file_is_unchanged(self):
        # Both paths have 6 bytes, but "é" takes more bits than "bb" in a module file.
        old, new = "/x/wé", "/x/wbb"
        buf = bytearray(100)
        relocate.set_bits(buf, 21, relocate.vbr6_bits(old))
        data = bytes(buf) + "/x/wé/a.swift".encode()
        path = self.file("m.pcm", data)
        with self.assertRaises(ValueError):
            relocate.patch_file(path, old.encode(), new.encode(), relocate.vbr6_bits(old), relocate.vbr6_bits(new), 100)
        self.assertEqual(read(path), data)

    def test_untouched_file_is_not_written(self):
        path = self.file("a.txt", b"nothing here")
        before = os.stat(path).st_mtime_ns
        self.assertEqual(relocate.patch_file(path, b"/x/wa", b"/x/wb", [], [], 0), (0, 0))
        self.assertEqual(os.stat(path).st_mtime_ns, before)

    # SwiftPM makes the files of a git checkout read-only (mode 0444). `.git/config` holds the root.

    def read_only_file(self, name, data):
        path = self.file(name, data)
        os.chmod(path, 0o444)
        return path

    def test_a_read_only_file_is_patched_and_keeps_its_mode(self):
        path = self.read_only_file("config", b"url = /x/wa/.build/repositories/lib")
        self.assertEqual(relocate.patch_file(path, b"/x/wa", b"/x/wb", [], [], 0), (1, 0))
        self.assertEqual(read(path), b"url = /x/wb/.build/repositories/lib")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o444)

    def test_a_read_only_file_without_the_root_is_not_touched(self):
        # Not even a chmod: it would change the ctime.
        path = self.read_only_file("HEAD", b"ref: refs/heads/main")
        before = os.stat(path)
        self.assertEqual(relocate.patch_file(path, b"/x/wa", b"/x/wb", [], [], 0), (0, 0))
        after = os.stat(path)
        self.assertEqual((after.st_mode, after.st_ctime_ns), (before.st_mode, before.st_ctime_ns))

    def test_a_failed_write_puts_the_mode_back(self):
        data = b"url = /x/wa/.build"
        path = self.read_only_file("config", data)
        real_open = open

        def open_that_fails_on_write(file, mode="r", *args, **kwargs):
            if mode == "r+b":
                raise OSError("disk error")
            return real_open(file, mode, *args, **kwargs)

        with mock.patch("nap.relocate.open", open_that_fails_on_write, create=True):
            with self.assertRaisesRegex(OSError, "disk error"):
                relocate.patch_file(path, b"/x/wa", b"/x/wb", [], [], 0)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o444)
        self.assertEqual(read(path), data)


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


class BuildProblem(unittest.TestCase):
    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, True)
        self.build = os.path.join(self.base, ".build")

    def test_a_real_folder_is_fine(self):
        os.makedirs(self.build)
        self.assertIsNone(relocate.build_problem(self.build))

    def test_a_folder_that_does_not_exist_is_not_a_symlink_problem(self):
        self.assertIsNone(relocate.build_problem(self.build))

    def test_a_symlink_to_a_folder_is_a_problem_and_the_text_names_the_link(self):
        os.makedirs(os.path.join(self.base, "elsewhere"))
        os.symlink(os.path.join(self.base, "elsewhere"), self.build)
        self.assertEqual(relocate.build_problem(self.build), "%s is a symlink. Use a real folder." % self.build)

    def test_a_symlink_to_nothing_is_a_problem(self):
        os.symlink(os.path.join(self.base, "nowhere"), self.build)
        self.assertIn("symlink", relocate.build_problem(self.build))


class Relocate(unittest.TestCase):
    def test_different_length_is_refused(self):
        with self.assertRaises(ValueError):
            relocate.relocate(tempfile.mkdtemp(), "/x/wa", "/x/wbb")

    def test_a_symlinked_build_folder_is_refused_and_the_folder_behind_it_is_not_written(self):
        base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        os.makedirs(os.path.join(base, "elsewhere"))
        path = os.path.join(base, "elsewhere", "f.d")
        write(path, b"/x/wa/a.swift")
        build = os.path.join(base, ".build")
        os.symlink(os.path.join(base, "elsewhere"), build)
        with self.assertRaisesRegex(ValueError, "symlink"):
            relocate.relocate(build, "/x/wa", "/x/wb")
        self.assertEqual(read(path), b"/x/wa/a.swift")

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

    def test_a_read_only_file_is_patched_and_keeps_its_mode_and_mtime(self):
        root = tempfile.mkdtemp()
        os.makedirs(os.path.join(root, "checkouts", "lib", ".git"))
        path = os.path.join(root, "checkouts", "lib", ".git", "config")
        write(path, b"url = /x/wa/.build/repositories/lib")
        os.utime(path, ns=(1_000_000_000, 1_000_000_000))
        os.chmod(path, 0o444)
        stats = relocate.relocate(root, "/x/wa", "/x/wb")
        self.assertEqual(stats["patched"], 1)
        self.assertEqual(read(path), b"url = /x/wb/.build/repositories/lib")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o444)
        self.assertEqual(os.stat(path).st_mtime_ns, 1_000_000_000)


if __name__ == "__main__":
    unittest.main()
