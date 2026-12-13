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


class Manifest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "debug.yaml")
        with open(self.path, "w") as f:
            f.write(SAMPLE)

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
