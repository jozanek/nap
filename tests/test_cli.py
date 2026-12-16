import contextlib
import io
import os
import tempfile
import unittest

from nap import cli, manifest


class NoBuild(unittest.TestCase):
    """Commands that read a build must say so when the folder has none."""

    def setUp(self):
        self.root = tempfile.mkdtemp()

    def run_cli(self, *argv):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, err.getvalue()

    def test_read_commands_raises_a_clear_error(self):
        with self.assertRaises(manifest.NoManifest) as cm:
            manifest.read_commands(os.path.join(self.root, ".build", "debug.yaml"))
        self.assertTrue(cm.exception.path.endswith("debug.yaml"))

    def test_doctor_says_to_build_first(self):
        code, err = self.run_cli("doctor", self.root)
        self.assertEqual(code, 2)
        self.assertIn("does not exist", err)
        self.assertIn("nap build " + self.root, err)

    def test_trim_says_to_build_first(self):
        code, err = self.run_cli("trim", self.root)
        self.assertEqual(code, 2)
        self.assertIn("`nap build %s`" % self.root, err)

    def test_a_release_build_needs_the_release_flag(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli.main(["doctor", self.root, "--configuration", "release"])
        self.assertEqual(code, 2)
        self.assertIn("release.yaml does not exist", err.getvalue())
        self.assertIn("`nap build %s -- -c release`" % self.root, err.getvalue())
        self.assertIn("replaces the saved flags", err.getvalue())


if __name__ == "__main__":
    unittest.main()
