"""The real toolchain, and the fake one that the fast tests use. `Contract` holds the tests for both."""
import inspect
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from nap.swift import doctor, manifest, toolchain
from nap.swift.flags import Settings
from nap.swift.toolchain import Toolchain, ToolchainError

from .fake_toolchain import FakeToolchain, module_args
from .test_integration import SLOW, write_files
from .util import arguments_hash, read, write

DX = ["-Xswiftc", "-DX"]
# One module, `M`, as in the fake toolchain.
PACKAGE = {
    "Package.swift": (
        "// swift-tools-version: 5.9\nimport PackageDescription\n"
        'let package = Package(name: "Tiny", targets: [.target(name: "M")])\n'
    ),
    "Sources/M/M.swift": "public func m() -> Int { 1 }\n",
}


class Commands(unittest.TestCase):
    """The exact command line that each operation starts. Only the slow tests run them."""

    def command(self, name, *args, returncode=0):
        done = subprocess.CompletedProcess([], returncode)
        with mock.patch.object(toolchain.subprocess, "run", return_value=done) as run:
            getattr(Toolchain(), name)(*args)
        return run.call_args.args[0]

    def test_build(self):
        self.assertEqual(self.command("build", "/r", Settings(True, ["-DX"])),
                         ["swift", "build", "--package-path", "/r", "--build-tests", "-DX"])
        self.assertEqual(self.command("build", "/r", Settings(False, [])), ["swift", "build", "--package-path", "/r"])

    def test_test_has_no_build_tests_flag(self):
        self.assertEqual(self.command("test", "/r", ["-DX", "--filter", "A"]),
                         ["swift", "test", "--package-path", "/r", "-DX", "--filter", "A"])

    def test_plan(self):
        self.assertEqual(
            self.command("plan", "/r", Settings(True, ["-DX"])),
            ["swift", "build", "--package-path", "/r", "--build-tests", "--print-manifest-job-graph", "-DX"])
        self.assertEqual(
            self.command("plan", "/r", Settings(False, ["-DX"])),
            ["swift", "build", "--package-path", "/r", "--print-manifest-job-graph", "-DX"])

    def test_clone(self):
        self.assertEqual(self.command("clone", "/a/.build", "/b/.build"), ["cp", "-cpR", "/a/.build", "/b/.build"])

    def test_a_failed_plan_or_clone_raises(self):
        for name, args in (("plan", ("/r", Settings(True, []))), ("clone", ("/a/.build", "/b/.build"))):
            with self.subTest(name=name), self.assertRaisesRegex(ToolchainError, r"failed \(exit code 1\)$"):
                self.command(name, *args, returncode=1)


class Hashing(unittest.TestCase):
    """The question to swift-driver. A mock takes the place of `swiftc`."""

    def swiftc(self, returncode):
        done = subprocess.CompletedProcess([], returncode)
        return mock.patch.object(toolchain.subprocess, "run", return_value=done)

    def test_it_asks_swiftc_once_and_remembers_the_answer(self):
        for returncode, answer in ((0, True), (1, False)):
            with self.subTest(returncode=returncode), self.swiftc(returncode) as run:
                real = Toolchain()
                self.assertEqual([real.supports_hashing(), real.supports_hashing()], [answer, answer])
                self.assertEqual(run.call_count, 1)

    def test_a_given_answer_wins_and_nothing_is_asked(self):
        for answer in (True, False):
            with self.subTest(answer=answer), self.swiftc(0) as run:
                self.assertEqual(Toolchain(hashing=answer).supports_hashing(), answer)
                run.assert_not_called()


def compile_args(root):
    """The arguments of `swiftc` for the module `M`, from the manifest of ROOT."""
    [(argv, _)] = manifest.compile_commands(manifest.manifest_path(root))
    return argv[1:]


def value_of(option, args):
    return args[args.index(option) + 1]


def record_of(root):
    """The build record of `M`. Its name depends on the Swift version (`primary.priors` or `master.priors`)."""
    folder = os.path.dirname(value_of("-output-file-map", compile_args(root)))
    [name] = [name for name in os.listdir(folder) if name.endswith(".priors")]
    return os.path.join(folder, name)


class Contract:
    """What nap expects from a toolchain. `FakeContract` and `RealContract` run these tests."""

    def toolchain(self):
        raise NotImplementedError

    def failing(self, name):
        """A toolchain in which the operation NAME on `self.root` fails."""
        raise NotImplementedError

    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, True)
        self.root = self.new_root("wt-a")

    def new_root(self, name):
        root = os.path.join(self.base, name)
        write_files(root, PACKAGE)
        return root

    def build(self, flags=()):
        done = self.toolchain().build(self.root, Settings(False, flags), capture=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_build_is_one_that_nap_understands(self):
        self.build(DX)
        self.assertEqual(doctor.doctor(self.root), [("M", "match")])

    def test_a_plan_writes_the_manifest_and_keeps_the_build_record(self):
        self.build(DX)
        record = read(record_of(self.root))
        self.toolchain().plan(self.root, Settings(False, ["-Xswiftc", "-DY"]))
        self.assertIn("-DY", compile_args(self.root))
        self.assertEqual(read(record_of(self.root)), record)
        self.assertEqual(doctor.doctor(self.root), [("M", "no match")])

    def test_the_words_after_xswiftc_reach_the_compiler_in_the_same_order(self):
        self.toolchain().plan(self.root, Settings(False, ["-Xswiftc", "-DY", "-Xswiftc", "-DX"]))
        self.assertEqual([a for a in compile_args(self.root) if a in ("-DX", "-DY")], ["-DY", "-DX"])

    def test_the_manifest_shows_the_module_and_the_name_of_the_root_package(self):
        for folder, package in (("wt-b", "wt_b"), ("Wt.A-b", "wt_a_b"), ("12-ab", "_2_ab")):
            with self.subTest(folder=folder):
                root = self.new_root(folder)
                self.toolchain().plan(root, Settings(False, []))
                args = compile_args(root)
                self.assertEqual((value_of("-module-name", args), value_of("-package-name", args)), ("M", package))
                # `PackageStructure` lists this folder, so nap knows that `M` belongs to the root package.
                self.assertIn('"%s/Sources/M/"' % root, read(manifest.manifest_path(root), "r"))

    def test_a_failed_plan_raises_and_keeps_the_old_manifest(self):
        self.build(DX)
        path = manifest.manifest_path(self.root)
        before = read(path)
        with self.assertRaisesRegex(ToolchainError, r"^planning the build in .*wt-a failed \(exit code 1\)$"):
            self.failing("plan").plan(self.root, Settings(False, ["-Xswiftc", "-DY"]))
        self.assertEqual(read(path), before)

    def test_a_failed_build_or_test_returns_its_exit_code(self):
        self.assertEqual(self.failing("build").build(self.root, Settings(False, []), capture=True).returncode, 1)
        self.assertEqual(self.failing("test").test(self.root, [], capture=True).returncode, 1)

    def test_a_clone_is_a_full_copy(self):
        self.build()
        record = record_of(self.root)
        source, target = os.path.join(self.root, ".build"), os.path.join(self.base, "copy")
        os.utime(record, ns=(1, 10**18))
        self.toolchain().clone(source, target)
        copied = os.path.join(target, os.path.relpath(record, source))
        self.assertEqual(read(copied), read(record))
        self.assertEqual(os.stat(copied).st_mtime_ns, 10**18)  # `restore` needs the file times

    def test_a_clone_to_a_symlink_goes_into_the_folder_behind_it(self):
        # `cp` does this, and `restore` has a check for it.
        source, target = os.path.join(self.base, "source"), os.path.join(self.base, "link")
        os.makedirs(source)
        write(os.path.join(source, "f"), b"x")
        os.makedirs(os.path.join(self.base, "elsewhere"))
        os.symlink(os.path.join(self.base, "elsewhere"), target)
        self.toolchain().clone(source, target)
        self.assertEqual(read(os.path.join(self.base, "elsewhere", "source", "f")), b"x")

    def test_a_failed_clone_raises(self):
        source = os.path.join(self.root, ".build")  # there is no build yet
        with self.assertRaisesRegex(ToolchainError, r"^copying .*\.build failed \(exit code 1\)$"):
            self.failing("clone").clone(source, os.path.join(self.base, "copy"))


class FakeContract(Contract, unittest.TestCase):
    def toolchain(self):
        return FakeToolchain()

    def failing(self, name):
        return FakeToolchain(fail=name)


@unittest.skipUnless(SLOW, "set NAP_SLOW=1 (needs macOS and Swift)")
class RealContract(Contract, unittest.TestCase):
    def toolchain(self):
        return Toolchain()

    def failing(self, name):
        # A clone fails because its source is missing. All other operations read `Package.swift`.
        write(os.path.join(self.root, "Package.swift"), "// swift-tools-version: 5.9\nthis is not Swift\n", "w")
        return Toolchain()


def operations(cls):
    """The public methods of CLS with their parameters."""
    return {name: str(inspect.signature(f)) for name, f in inspect.getmembers(cls, inspect.isfunction)
            if not name.startswith("_")}


class Fake(unittest.TestCase):
    """What only the fake toolchain does."""

    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, True)
        self.root = os.path.join(self.base, "wt-a")

    def test_it_has_the_operations_of_the_real_one(self):
        self.assertEqual(operations(FakeToolchain), operations(Toolchain))

    def test_other_flags_and_another_folder_give_another_hash(self):
        hashes = {arguments_hash(module_args(root, flags)) for root in ("/x/wt-a", "/x/wt-b")
                  for flags in ([], DX, ["-Xswiftc", "-DY"])}
        self.assertEqual(len(hashes), 6)

    def test_a_flag_that_it_does_not_know_is_an_error(self):
        for flags in (["-Xcc", "-DC"], ["--sanitize", "address"], ["-c", "release"], ["-v"], DX + ["-Xswiftc"]):
            for name in ("build", "plan"):
                with self.subTest(flags=flags, name=name), self.assertRaisesRegex(ValueError, "knows only"):
                    getattr(FakeToolchain(), name)(self.root, Settings(True, flags))

    def test_a_failed_build_or_plan_writes_nothing(self):
        FakeToolchain(fail="build").build(self.root, Settings(True, []))
        with self.assertRaises(ToolchainError):
            FakeToolchain(fail="plan").plan(self.root, Settings(True, []))
        self.assertFalse(os.path.exists(self.root))

    def test_a_failed_clone_leaves_a_part(self):
        target = os.path.join(self.base, "copy")
        with self.assertRaises(ToolchainError):
            FakeToolchain(fail="clone").clone(self.root, target)
        self.assertEqual(os.listdir(target), [])

    def test_it_remembers_the_calls(self):
        fake = FakeToolchain(fail="test")
        fake.build(self.root, Settings(False, DX), capture=True)
        fake.plan(self.root, Settings(True, []))
        fake.test(self.root, ["--filter", "A"])
        self.assertEqual(fake.calls, [
            ("build", self.root, Settings(False, DX)),
            ("plan", self.root, Settings(True, [])),
            ("test", self.root, ["--filter", "A"]),
        ])


if __name__ == "__main__":
    unittest.main()
