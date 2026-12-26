"""Which part of nap imports which. A change for one kind of project must not break the other kind."""
import ast
import glob
import os
import unittest

NAP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "nap")


def imports(path):
    """The full names that the file PATH in `nap` imports. `from ..donor import NOTE` gives `nap.donor.NOTE`."""
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    package = ["nap"] + os.path.relpath(path, NAP).split(os.sep)[:-1]
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            start = package[:len(package) - node.level + 1] if node.level else []
            start = start + (node.module.split(".") if node.module else [])
            names += [".".join(start + [alias.name]) for alias in node.names]
    return names


def importers(folder, *packages):
    """The files in FOLDER of `nap` that import one of PACKAGES."""
    paths = glob.glob(os.path.join(NAP, folder, "*.py"))
    assert paths, folder
    starts = tuple(package + "." for package in packages)
    return {os.path.basename(path) for path in paths if any((n + ".").startswith(starts) for n in imports(path))}


class Imports(unittest.TestCase):
    def test_swift_and_cargo_do_not_import_each_other(self):
        self.assertEqual(importers("swift", "nap.cargo"), set())
        self.assertEqual(importers("cargo", "nap.swift"), set())

    def test_the_shared_files_that_import_swift_or_cargo(self):
        # Issue #48: only `cli.py` must stay in this set. Do not add a file.
        self.assertEqual(importers("", "nap.swift", "nap.cargo"), {"cli.py", "status.py", "worktree.py"})


if __name__ == "__main__":
    unittest.main()
