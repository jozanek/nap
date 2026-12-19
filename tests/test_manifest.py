import json
import os
import tempfile
import unittest

from nap import manifest

SAMPLE = """client:
  name: basic

commands:
  "C.Tiny-debug.module":
    tool: shell
    inputs: ["/r/Sources/Tiny/A.swift"]
    outputs: ["/r/.build/debug/Tiny.build/A.swift.o"]
    description: "Compiling Swift Module 'Tiny' (1 sources)"
    args: ["/t/bin/swiftc","-module-name","Tiny","-output-file-map","/r/.build/debug/Tiny.build/output-file-map.json","-incremental","-c"]

  "C.tiny-cli-debug.exe":
    tool: shell
    inputs: ["/r/.build/debug/Tiny.build/A.swift.o"]
    outputs: ["/r/.build/debug/tiny-cli"]
    description: "Linking ./.build/debug/tiny-cli"
    args: ["/t/bin/swiftc","-o","/r/.build/debug/tiny-cli"]

  "C.tiny-cli-debug.exe-entitlements":
    tool: shell
    outputs: ["<tiny-cli-debug.exe-CodeSigning>"]
    description: "Applying debug entitlements to ./.build/debug/tiny-cli"
    args: ["codesign","--force"]
"""


STRUCTURE = """commands:
  "PackageStructure":
    tool: package-structure-tool
    inputs: ["/r/Sources/Tiny/","/r/Tests/TinyTests/","/r/Package.swift"]

  "C.Tiny-debug.module":
    tool: shell
    inputs: ["/r/Sources/Tiny/A.swift","/r/.build/debug/Tiny.build/derived.swift"]
    args: ["/t/bin/swiftc","-module-name","Tiny","-output-file-map","/o/Tiny.json","-incremental"]

  "C.Runner-debug.module":
    tool: shell
    inputs: ["/r/.build/debug/Runner.build/runner.swift"]
    args: ["/t/bin/swiftc","-module-name","Runner","-output-file-map","/o/Runner.json","-incremental"]

  "C.Dep-debug.module":
    tool: shell
    inputs: ["/d/Sources/Dep/D.swift"]
    args: ["/t/bin/swiftc","-module-name","Dep","-output-file-map","/o/Dep.json","-incremental"]

  "C.TinyX-debug.module":
    tool: shell
    inputs: ["/r/Sources/TinyX/X.swift"]
    args: ["/t/bin/swiftc","-module-name","TinyX","-output-file-map","/o/TinyX.json","-incremental"]

  "C.Tiny-debug.link":
    tool: shell
    inputs: ["/r/Sources/Tiny/A.swift"]
    args: ["/t/bin/swiftc","-o","/r/.build/debug/tiny"]
"""


class Manifest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "debug.yaml")
        with open(self.path, "w") as f:
            f.write(SAMPLE)

    def root_modules(self, text):
        with open(self.path, "w") as f:
            f.write(text)
        return [manifest.module_name(argv[1:]) for argv in manifest.root_compile_commands(self.path)]

    def test_the_root_modules_have_a_source_in_a_target_folder(self):
        # Not found: Dep (another package), Runner (only a generated source), TinyX (its folder only starts
        # with the letters of a target folder) and the link command (no module compile).
        self.assertEqual(self.root_modules(STRUCTURE), ["Tiny"])

    def test_without_package_structure_no_module_is_a_root_module(self):
        self.assertEqual(self.root_modules(SAMPLE), [])

    def test_read_commands(self):
        commands = manifest.read_commands(self.path)
        self.assertEqual([c["name"] for c in commands],
                         ["C.Tiny-debug.module", "C.tiny-cli-debug.exe", "C.tiny-cli-debug.exe-entitlements"])
        self.assertEqual(commands[0]["tool"], "shell")
        self.assertEqual(commands[0]["inputs"], ["/r/Sources/Tiny/A.swift"])

    def test_compile_commands_only_return_module_compiles(self):
        found = list(manifest.compile_commands(self.path))
        self.assertEqual(len(found), 1)
        self.assertEqual(manifest.module_name(found[0][1:]), "Tiny")

    def test_link_outputs_skip_virtual_nodes(self):
        self.assertEqual(manifest.link_outputs(self.path), ["/r/.build/debug/tiny-cli"])

    def test_priors_sit_next_to_the_output_file_map(self):
        args = list(manifest.compile_commands(self.path))[0][1:]
        self.assertEqual(manifest.priors_path(args), "/r/.build/debug/Tiny.build/primary.priors")

    def test_priors_are_named_after_the_swiftdeps_file_of_the_output_file_map(self):
        folder = tempfile.mkdtemp()
        for name in ("primary", "master"):
            ofm = os.path.join(folder, name + ".json")
            with open(ofm, "w") as f:
                json.dump({"": {"swift-dependencies": "/x/%s.swiftdeps" % name}}, f)
            self.assertEqual(manifest.priors_path(["-output-file-map", ofm]), os.path.join(folder, name + ".priors"))


if __name__ == "__main__":
    unittest.main()
