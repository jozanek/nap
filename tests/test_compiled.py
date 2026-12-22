"""What `CompiledModule` reads from one command line. The hash check is in `test_fix_hashes.py`."""
import json
import os
import tempfile
import unittest

from nap import compiled

from .util import SWIFTC, add_module, make_root


def compiled_module(*options, ofm="/r/.build/debug/Tiny.build/output-file-map.json"):
    argv = [SWIFTC, "-module-name", "Tiny", "-output-file-map", ofm, "-incremental"] + list(options)
    return compiled.CompiledModule(argv)


class PackageName(unittest.TestCase):
    def test_the_value_comes_from_the_command_line(self):
        self.assertEqual(compiled_module("-package-name", "wt_b", "-c").package, "wt_b")

    def test_no_option_gives_none(self):
        self.assertIsNone(compiled_module("-c").package)

    def test_an_option_without_a_value_gives_none(self):
        self.assertIsNone(compiled_module("-c", "-package-name").package)


class Record(unittest.TestCase):
    def test_it_sits_next_to_the_output_file_map(self):
        self.assertEqual(compiled_module().record, "/r/.build/debug/Tiny.build/primary.priors")

    def test_it_is_named_after_the_swiftdeps_file_of_the_output_file_map(self):
        folder = tempfile.mkdtemp()
        for name in ("primary", "master"):
            ofm = os.path.join(folder, name + ".json")
            with open(ofm, "w") as f:
                json.dump({"": {"swift-dependencies": "/x/%s.swiftdeps" % name}}, f)
            self.assertEqual(compiled_module(ofm=ofm).record, os.path.join(folder, name + ".priors"))


class Load(unittest.TestCase):
    def facts(self, root):
        return [(m.name, m.package, m.has_root_name) for m in compiled.load(root)]

    def test_a_module_has_the_root_name_if_its_package_name_is_the_one_of_a_root_module(self):
        root, _ = make_root(tempfile.mkdtemp(), "wt-a")
        add_module(root, "R", "wt_a", [root + "/.build/debug/R.build/runner.swift"])  # the runner of the tests
        add_module(root, "D", "lib_one", ["/lib-one/Sources/D/D.swift"])
        self.assertEqual(self.facts(root), [("M", "wt_a", True), ("R", "wt_a", True), ("D", "lib_one", False)])

    def test_without_package_structure_no_module_has_the_root_name(self):
        root, _ = make_root(tempfile.mkdtemp(), "wt-a", structure=False)
        self.assertEqual(self.facts(root), [("M", "wt_a", False)])


if __name__ == "__main__":
    unittest.main()
