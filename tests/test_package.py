"""The package that pip installs. `bin/nap` and all other tests run from the checkout.

So only this test sees a folder or a file that is missing in `pyproject.toml`.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from .util import make_root, write_priors

CHECKOUT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def files(folder):
    """The paths of all files in FOLDER, without the ones that Python makes."""
    return {os.path.relpath(os.path.join(parent, name), folder)
            for parent, _, names in os.walk(folder) for name in names if not name.endswith(".pyc")}


@unittest.skipUnless(os.environ.get("NAP_SLOW") == "1", "slow: pip gets setuptools from the network")
class InstalledPackage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = os.path.realpath(tempfile.mkdtemp())
        cls.addClassCleanup(shutil.rmtree, cls.base, True)
        # setuptools writes a `build` folder next to the source, and packs what an older build left there.
        source = os.path.join(cls.base, "source")
        shutil.copytree(os.path.join(CHECKOUT, "nap"), os.path.join(source, "nap"))
        for name in ("pyproject.toml", "README.md"):
            shutil.copy(os.path.join(CHECKOUT, name), source)
        cls.installed = os.path.join(cls.base, "installed")
        r = subprocess.run([sys.executable, "-m", "pip", "install", "--no-deps", "--target", cls.installed, source],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr

    def test_it_has_every_file(self):
        self.assertEqual(files(os.path.join(self.installed, "nap")), files(os.path.join(CHECKOUT, "nap")))

    def test_cargo_can_start_the_wrapper(self):
        self.assertTrue(os.access(os.path.join(self.installed, "nap", "cargo", "nap-rustc"), os.X_OK))

    def test_the_command_works(self):
        root, args = make_root(self.base, "wt-a")
        write_priors(root, args)
        r = subprocess.run([os.path.join(self.installed, "bin", "nap"), "doctor", root], cwd=self.base,
                           env=dict(os.environ, PYTHONPATH=self.installed), capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn("All modules match.", r.stdout)  # it has read the options table


if __name__ == "__main__":
    unittest.main()
