"""`check_old_build` on folders that were never built (no Swift needed)."""
import os
import tempfile
import unittest

from nap import restore

from .util import write


class CheckOldBuild(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def test_a_folder_without_a_manifest_is_a_problem(self):
        problems = restore.check_old_build(self.root, hashing=False)
        self.assertEqual(len(problems), 1)
        self.assertIn("debug.yaml does not exist", problems[0])

    def test_the_message_names_the_configuration(self):
        problems = restore.check_old_build(self.root, configuration="release", hashing=False)
        self.assertIn("release.yaml does not exist", problems[0])

    def test_a_manifest_without_swift_compile_commands_is_a_problem(self):
        os.makedirs(os.path.join(self.root, ".build"))
        write(os.path.join(self.root, ".build", "debug.yaml"), "commands:\n", "w")
        self.assertEqual(restore.check_old_build(self.root, hashing=False), ["no Swift compile commands in the manifest"])


if __name__ == "__main__":
    unittest.main()
