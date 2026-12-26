"""Which part of nap imports which. A change for one kind of project must not break the other kind.

This test reads the import lines of each file. So it does not see that `cargo/idle.py` still loads the
Swift code through `worktree.py`.
"""
import ast
import glob
import os
import re
import unittest

from .util import CHECKOUT, read


def imported_words(path):
    """Every word in the import lines of the file PATH."""
    nodes = [node for node in ast.walk(ast.parse(read(path))) if isinstance(node, (ast.Import, ast.ImportFrom))]
    return {word for node in nodes for word in re.findall(r"\w+", ast.unparse(node))}


def importers(folder, *packages):
    """The files in FOLDER of `nap` that name one of PACKAGES in an import line."""
    paths = glob.glob(os.path.join(CHECKOUT, "nap", folder, "*.py"))
    assert paths, folder
    return {os.path.basename(path) for path in paths if imported_words(path) & set(packages)}


class Imports(unittest.TestCase):
    def test_swift_and_cargo_do_not_import_each_other(self):
        self.assertEqual(importers("swift", "cargo"), set())
        self.assertEqual(importers("cargo", "swift"), set())

    def test_the_shared_files_that_import_swift_or_cargo(self):
        # Issue #48: only `cli.py` must stay in this set. Do not add a file.
        self.assertEqual(importers("", "swift", "cargo"), {"cli.py", "status.py", "worktree.py"})


if __name__ == "__main__":
    unittest.main()
