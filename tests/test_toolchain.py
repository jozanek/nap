"""The real toolchain without Swift, and the toolchain that the fast tests use."""
import inspect
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from nap import doctor, toolchain
from nap.toolchain import Toolchain

from .fake_toolchain import FakeToolchain, arguments_hash, manifest_path, record_path
from .util import read, write


class Commands(unittest.TestCase):
    """The exact command lines. Only the slow tests run them."""

    def test_build(self):
        self.assertEqual(toolchain.build_command("/r", ["-DX"]),
                         ["swift", "build", "--package-path", "/r", "--build-tests", "-DX"])
        self.assertEqual(toolchain.build_command("/r", [], build_tests=False), ["swift", "build", "--package-path", "/r"])

    def test_test_has_no_build_tests_flag(self):
        self.assertEqual(toolchain.test_command("/r", ["-DX", "--filter", "A"]),
                         ["swift", "test", "--package-path", "/r", "-DX", "--filter", "A"])

    def test_plan(self):
        self.assertEqual(
            toolchain.plan_command("/r", ["-DX"]),
            ["swift", "build", "--package-path", "/r", "--build-tests", "--print-manifest-job-graph", "-DX"])
        self.assertEqual(
            toolchain.plan_command("/r", ["-DX"], build_tests=False),
            ["swift", "build", "--package-path", "/r", "--print-manifest-job-graph", "-DX"])

    def test_clone(self):
        self.assertEqual(toolchain.clone_command("/a/.build", "/b/.build"), ["cp", "-cpR", "/a/.build", "/b/.build"])


class RealToolchain(unittest.TestCase):
    """The parts of the real toolchain that need no Swift. A mock takes the place of the programs."""

    def programs(self, returncode):
        done = subprocess.CompletedProcess([], returncode)
        return mock.patch.object(toolchain.subprocess, "run", return_value=done)

    def test_it_asks_swiftc_once_and_remembers_the_answer(self):
        for returncode, answer in ((0, True), (1, False)):
            with self.subTest(returncode=returncode), self.programs(returncode) as run:
                real = Toolchain()
                self.assertEqual([real.supports_hashing(), real.supports_hashing()], [answer, answer])
                self.assertEqual(run.call_count, 1)

    def test_a_failed_program_gives_its_exit_code_and_no_error(self):
        with self.programs(3) as run:
            real = Toolchain()
            for done in (real.build("/r", []), real.test("/r", []), real.plan("/r", []), real.clone("/a", "/b")):
                self.assertEqual(done.returncode, 3)
            for call in run.call_args_list:
                self.assertFalse(call.kwargs.get("check"))  # `check=True` would raise


def operations(cls):
    """The public methods of CLS with their parameters."""
    return {name: str(inspect.signature(f)) for name, f in inspect.getmembers(cls, inspect.isfunction)
            if not name.startswith("_")}


class Fake(unittest.TestCase):
    """The files and the answers of the fake toolchain."""

    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, True)
        self.root = os.path.join(self.base, "wt-a")

    def test_it_has_the_operations_of_the_real_one(self):
        self.assertEqual(operations(FakeToolchain), operations(Toolchain))

    def test_a_build_is_one_that_nap_understands(self):
        FakeToolchain().build(self.root, ["-Xswiftc", "-DX"])
        self.assertEqual(doctor.doctor(self.root), [("M", "match")])

    def test_other_flags_and_another_folder_give_another_hash(self):
        hashes = {arguments_hash(root, flags) for root in ("/x/wt-a", "/x/wt-b")
                  for flags in ([], ["-Xswiftc", "-DX"], ["-Xswiftc", "-DY"])}
        self.assertEqual(len(hashes), 6)

    def test_a_plan_writes_the_manifest_and_keeps_the_build_record(self):
        fake = FakeToolchain()
        fake.build(self.root, ["-Xswiftc", "-DX"])
        record = read(record_path(self.root))
        fake.plan(self.root, ["-Xswiftc", "-DY"])
        self.assertIn(b"-DY", read(manifest_path(self.root)))
        self.assertEqual(read(record_path(self.root)), record)
        self.assertEqual(doctor.doctor(self.root), [("M", "no match")])

    def test_a_clone_is_a_full_copy(self):
        fake = FakeToolchain()
        fake.build(self.root, [])
        source, target = os.path.join(self.root, ".build"), os.path.join(self.base, "copy")
        os.utime(record_path(self.root), ns=(1, 10**18))
        self.assertEqual(fake.clone(source, target).returncode, 0)
        copied = os.path.join(target, os.path.relpath(record_path(self.root), source))
        self.assertEqual(read(copied), read(record_path(self.root)))
        self.assertEqual(os.stat(copied).st_mtime_ns, 10**18)  # `restore` needs the file times

    def test_a_clone_to_a_symlink_goes_into_the_folder_behind_it(self):
        # `cp` does this, and `restore` has a check for it.
        source, target = os.path.join(self.base, "source"), os.path.join(self.base, "link")
        os.makedirs(source)
        write(os.path.join(source, "f"), b"x")
        os.makedirs(os.path.join(self.base, "elsewhere"))
        os.symlink(os.path.join(self.base, "elsewhere"), target)
        FakeToolchain().clone(source, target)
        self.assertEqual(read(os.path.join(self.base, "elsewhere", "source", "f")), b"x")

    def test_a_failed_operation_gives_an_exit_code_and_writes_no_build(self):
        for name in ("build", "plan"):
            with self.subTest(name=name):
                done = getattr(FakeToolchain(fail=name), name)(self.root, [])
                self.assertEqual(done.returncode, 1)
                self.assertFalse(os.path.exists(self.root))
        self.assertEqual(FakeToolchain(fail="test").test(self.root, []).returncode, 1)

    def test_a_failed_clone_leaves_a_part(self):
        target = os.path.join(self.base, "copy")
        self.assertEqual(FakeToolchain(fail="clone").clone(self.root, target).returncode, 1)
        self.assertEqual(os.listdir(target), [])

    def test_it_remembers_the_calls(self):
        fake = FakeToolchain(fail="plan")
        fake.build(self.root, ["-DX"], build_tests=False, capture=True)
        fake.plan(self.root, [])
        fake.test(self.root, ["--filter", "A"])
        self.assertEqual(fake.calls, [
            ("build", self.root, ["-DX"], False),
            ("plan", self.root, [], True),
            ("test", self.root, ["--filter", "A"]),
        ])


if __name__ == "__main__":
    unittest.main()
