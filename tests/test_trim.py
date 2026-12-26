"""`trim` deletes link outputs inside `.build`, and nothing else."""
import json
import os
import tempfile
import unittest

from nap.swift import trim

from .util import write


class Trim(unittest.TestCase):
    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp())
        self.root = os.path.join(self.base, "wt-a")
        self.build = os.path.join(self.root, ".build")
        os.makedirs(os.path.join(self.build, "debug"))

    def make_manifest(self, outputs):
        """A manifest with one link command that writes OUTPUTS."""
        text = 'commands:\n  "C.link":\n    tool: shell\n    outputs: %s\n    description: "Linking tiny"\n    args: ["swiftc"]\n'
        write(os.path.join(self.build, "debug.yaml"), text % json.dumps(outputs), "w")

    def test_a_link_output_is_deleted(self):
        binary = os.path.join(self.build, "debug", "tiny-cli")
        write(binary, b"x" * 100)
        self.make_manifest([binary])
        self.assertEqual(trim.trim(self.root), [(binary, 100)])
        self.assertFalse(os.path.exists(binary))

    def test_a_dry_run_reports_the_file_and_keeps_it(self):
        binary = os.path.join(self.build, "debug", "tiny-cli")
        write(binary, b"x" * 100)
        self.make_manifest([binary])
        self.assertEqual(trim.trim(self.root, dry_run=True), [(binary, 100)])
        self.assertTrue(os.path.exists(binary))

    def test_a_file_outside_the_build_folder_stays(self):
        outside = os.path.join(self.base, "precious")
        write(outside, b"keep")
        self.make_manifest([outside])
        self.assertEqual(trim.trim(self.root), [])
        self.assertTrue(os.path.exists(outside))

    def test_a_folder_with_the_same_start_of_the_name_stays(self):
        # `.build-other` starts with `.build`, but it is not inside `.build`.
        other = os.path.join(self.root, ".build-other", "tiny-cli")
        os.makedirs(os.path.dirname(other))
        write(other, b"keep")
        self.make_manifest([other])
        self.assertEqual(trim.trim(self.root), [])
        self.assertTrue(os.path.exists(other))

    def test_a_link_that_points_outside_the_build_folder_stays(self):
        outside = os.path.join(self.base, "precious")
        write(outside, b"keep")
        link = os.path.join(self.build, "debug", "tiny-cli")
        os.symlink(outside, link)
        self.make_manifest([link])
        self.assertEqual(trim.trim(self.root), [])
        self.assertTrue(os.path.exists(outside))
        self.assertTrue(os.path.islink(link))

    def test_a_folder_stays(self):
        bundle = os.path.join(self.build, "debug", "Tiny.xctest")
        os.makedirs(bundle)
        self.make_manifest([bundle])
        self.assertEqual(trim.trim(self.root), [])
        self.assertTrue(os.path.isdir(bundle))

    def test_a_missing_file_is_skipped(self):
        self.make_manifest([os.path.join(self.build, "debug", "gone")])
        self.assertEqual(trim.trim(self.root), [])


if __name__ == "__main__":
    unittest.main()
