"""What `CompiledModule` reads from one command line. The hash check is in `test_fix_hashes.py`."""
import json
import os
import tempfile
import unittest

from nap.swift import compiled

from .util import SWIFTC, add_module, make_root, priors_of, read, write, write_priors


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
        return [(m.name, m.package, m.in_root) for m in compiled.load(root)]

    def test_only_a_module_with_a_source_in_a_target_folder_is_in_the_root(self):
        root, _ = make_root(tempfile.mkdtemp(), "wt-a")
        add_module(root, "R", "wt_a", [root + "/.build/debug/R.build/runner.swift"])  # the runner of the tests
        add_module(root, "D", "lib_one", ["/lib-one/Sources/D/D.swift"])
        self.assertEqual(self.facts(root), [("M", "wt_a", True), ("R", "wt_a", False), ("D", "lib_one", False)])


class ReplaceInRecord(unittest.TestCase):
    def test_a_hash_that_is_not_there_exactly_once_is_an_error_and_nothing_is_written(self):
        root, args = make_root(tempfile.mkdtemp(), "wt-a")
        h = write_priors(root, args)
        module, = compiled.load(root)
        for data in (b"no hash", h.encode() * 2):
            with self.subTest(data=data[:8]):
                write(priors_of(root), data)
                with self.assertRaises(ValueError):
                    module.replace_in_record(h, "0" * 64)
                self.assertEqual(read(priors_of(root)), data)


if __name__ == "__main__":
    unittest.main()
