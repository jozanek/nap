"""End-to-end test with a tiny Swift package and the real Swift toolchain.

It builds one folder, restores a second folder from it, and reads swift-driver's
own remarks to see what the compiler did. It takes about 40 seconds.

Run it with:  python3 tests/run_all.py
"""
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import unittest

from .util import git, read

from nap.swift import build as swift_build, doctor, flags, manifest, relocate, restore, trim
from nap.swift.toolchain import Toolchain

TOOLCHAIN = Toolchain()
SLOW = os.environ.get("NAP_SLOW") == "1" and sys.platform == "darwin" and shutil.which("swift")
# nap needs a swift-driver that knows -enable-incremental-file-hashing (Swift 6.3, Xcode 26).
HASHING = bool(SLOW) and TOOLCHAIN.supports_hashing()

PACKAGE = """// swift-tools-version: 5.9
import PackageDescription
let package = Package(
    name: "Tiny",
    targets: [
        .target(name: "Tiny"),
        .executableTarget(name: "tiny-cli", dependencies: ["Tiny"]),
        .testTarget(name: "TinyTests", dependencies: ["Tiny"]),
    ]
)
"""
FILES = {
    "Package.swift": PACKAGE,
    "Sources/Tiny/A.swift": "public func a() -> Int { 1 }\n",
    "Sources/Tiny/B.swift": "public func b() -> Int { 2 }\n",
    "Sources/tiny-cli/main.swift": "import Tiny\nprint(a() + b())\n",
    "Tests/TinyTests/TinyTests.swift": (
        "import XCTest\n@testable import Tiny\n"
        "final class TinyTests: XCTestCase {\n    func testA() { XCTAssertEqual(a(), 1) }\n}\n"
    ),
}
# These flags show swift-driver's remarks. They do not change the compiler command line.
VERBOSE = ["-Xswiftc", "-v", "-Xswiftc", "-driver-show-incremental"]


# A package with a C target. Its folder is next to the donor, so clang stores its paths in module files.
LIBRARY = {
    "Package.swift": (
        "// swift-tools-version: 5.9\nimport PackageDescription\n"
        'let package = Package(name: "Lib", products: [.library(name: "CLib", targets: ["CLib"])], '
        'targets: [.target(name: "CLib")])\n'
    ),
    "Sources/CLib/include/CLib.h": "int clib(void);\n",
    "Sources/CLib/clib.c": '#include "CLib.h"\nint clib(void) { return 4; }\n',
}
# The tiny package with a dependency on LIBRARY in the folder `../wt-a lib`.
USES_LIBRARY = {
    "Package.swift": """// swift-tools-version: 5.9
import PackageDescription
let package = Package(
    name: "Tiny",
    dependencies: [.package(path: "../wt-a lib")],
    targets: [
        .target(name: "Tiny", dependencies: [.product(name: "CLib", package: "wt-a lib")]),
        .executableTarget(name: "tiny-cli", dependencies: ["Tiny"]),
        .testTarget(name: "TinyTests", dependencies: ["Tiny"]),
    ]
)
""",
    "Sources/Tiny/A.swift": "import CLib\npublic func a() -> Int { Int(clib()) - 3 }\n",
}

# A package with a Swift module. SwiftPM gives that module a `-package-name` from the folder name of the package.
SWIFT_LIBRARY = {
    "Package.swift": (
        "// swift-tools-version: 5.9\nimport PackageDescription\n"
        'let package = Package(name: "Lib", products: [.library(name: "Lib", targets: ["Lib"])], '
        'targets: [.target(name: "Lib")])\n'
    ),
    "Sources/Lib/Lib.swift": "public func lib() -> Int { 4 }\n",
}


def uses_swift_library(folder, url=None):
    """The tiny package with a dependency on SWIFT_LIBRARY.

    The dependency is the folder `../FOLDER`. With URL, it is the git repository at URL, and FOLDER is its name.
    """
    dependency = '.package(url: "%s", from: "1.0.0")' % url if url else '.package(path: "../%s")' % folder
    return {
        "Package.swift": """// swift-tools-version: 5.9
import PackageDescription
let package = Package(
    name: "Tiny",
    dependencies: [%s],
    targets: [
        .target(name: "Tiny", dependencies: [.product(name: "Lib", package: "%s")]),
        .executableTarget(name: "tiny-cli", dependencies: ["Tiny"]),
        .testTarget(name: "TinyTests", dependencies: ["Tiny"]),
    ]
)
"""
        % (dependency, folder),
        "Sources/Tiny/A.swift": "import Lib\npublic func a() -> Int { lib() - 3 }\n",
    }


def write_files(root, files):
    for name, text in files.items():
        path = os.path.join(root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)


def write_package(root, overrides=None):
    write_files(root, dict(FILES, **(overrides or {})))


def files_with(root, folder):
    """How many files under FOLDER hold the bytes of ROOT."""
    count = 0
    for dirpath, _dirs, names in os.walk(folder):
        for name in names:
            path = os.path.join(dirpath, name)
            if not os.path.islink(path):
                with open(path, "rb") as f:
                    count += os.fsencode(root) in f.read()
    return count


def module_files_with(root, folder):
    """How many `.pcm` files under FOLDER hold ROOT in their first 256 KiB, as a VBR6 bit string."""
    bits = relocate.vbr6_bits(root)
    count = 0
    for dirpath, _dirs, names in os.walk(folder):
        for name in names:
            if name.endswith(".pcm"):
                with open(os.path.join(dirpath, name), "rb") as f:
                    data = f.read()
                if relocate.find_bits(data, bits, relocate.PCM_HEADER):
                    count += 1
    return count


def build(root, extra=()):
    r = swift_build.build(TOOLCHAIN, root, capture=True, extra=extra)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout + r.stderr


def run_tool(root):
    return subprocess.run([os.path.join(root, ".build", "debug", "tiny-cli")], capture_output=True, text=True).stdout.strip()


def quiet(*_):
    pass


@unittest.skipUnless(SLOW and HASHING, "set NAP_SLOW=1 (needs macOS and Swift 6.3 or newer)")
class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = os.path.realpath(tempfile.mkdtemp())
        cls.a = os.path.join(cls.base, "wt-a")
        write_package(cls.a)
        build(cls.a)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def new_root(self, name, overrides=None):
        root = os.path.join(self.base, name)
        write_package(root, overrides)
        return root

    def test_build_saves_the_flags_and_adds_the_hashing_flag(self):
        build_tests, args = flags.load(self.a)
        self.assertTrue(build_tests)
        self.assertIn(flags.HASHING_FLAG, args)

    def test_doctor_matches_every_module(self):
        result = doctor.doctor(self.a)
        self.assertTrue(result)
        self.assertEqual({status for _, status in result}, {"match"})

    def test_restore_without_flags_skips_unchanged_files_and_builds_changed_ones(self):
        b = self.new_root("wt-b", {"Sources/Tiny/B.swift": "public func b() -> Int { 3 }\n"})
        result = restore.restore(TOOLCHAIN, self.a, b, log=quiet)  # the flags come from wt-a
        self.assertEqual({s for _, s in result}, {"patched"})
        self.assertEqual(flags.load(b), flags.load(self.a))
        out = build(b, VERBOSE)
        self.assertNotIn("different arguments", out)
        self.assertRegex(out, r"Skipping input:.*A\.swift")
        self.assertRegex(out, r"Scheduling changed input.*B\.swift")
        self.assertEqual(run_tool(b), "4")  # 1 + 3: the new code is in the binary

    def test_explicit_flags_get_the_hashing_flag_too(self):
        g = self.new_root("wt-g")
        # `-v` does not change the compiler hash, so only the hashing flag decides.
        result = restore.restore(TOOLCHAIN, self.a, g, ["-Xswiftc", "-v"], log=quiet)
        self.assertEqual({s for _, s in result}, {"patched"})
        self.assertIn(flags.HASHING_FLAG, flags.load(g)[1])

    def test_swift_test_uses_the_saved_flags_and_does_not_compile_again(self):
        b = self.new_root("wt-t")
        restore.restore(TOOLCHAIN, self.a, b, log=quiet)
        build(b)
        r = swift_build.test(TOOLCHAIN, b, ["--filter", "TinyTests"], capture=True)
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertNotIn("Compiling Tiny", out)

    def test_changed_flag_means_full_rebuild_and_correct_result(self):
        c = self.new_root("wt-c")
        _, saved = flags.load(self.a)
        result = restore.restore(TOOLCHAIN, self.a, c, saved + ["-Xswiftc", "-DEXTRA"], log=quiet)
        self.assertEqual({s for _, s in result}, {"command line changed"})
        out = build(c, VERBOSE)
        self.assertIn("different arguments", out)
        self.assertEqual(run_tool(c), "3")

    def test_trim_deletes_the_binary_and_the_build_makes_it_again(self):
        d = self.new_root("wt-d")
        restore.restore(TOOLCHAIN, self.a, d, log=quiet)
        build(d)
        binary = os.path.join(d, ".build", "debug", "tiny-cli")
        self.assertTrue(os.path.exists(binary))
        removed = trim.trim(d)
        # `.build/debug` is a link to `.build/<triple>/debug`; the manifest uses the real path.
        self.assertIn(os.path.realpath(binary), [os.path.realpath(p) for p, _ in removed])
        self.assertFalse(os.path.exists(binary))
        build(d)
        self.assertEqual(run_tool(d), "3")

    def plain_donor(self, name):
        """A donor that was built with plain `swift build`, so it has no saved flags."""
        root = self.new_root(name)
        r = subprocess.run(["swift", "build", "--package-path", root, "--build-tests",
                            "-Xswiftc", "-enable-incremental-file-hashing"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIsNone(flags.load(root))
        return root

    def test_flags_that_match_are_saved_in_a_donor_that_has_none(self):
        donor = self.plain_donor("wt-h")
        new = self.new_root("wt-i")
        result = restore.restore(TOOLCHAIN, donor, new, ["-Xswiftc", "-enable-incremental-file-hashing"], log=quiet)
        self.assertEqual({s for _, s in result}, {"patched"})
        self.assertEqual(flags.load(donor), flags.load(new))  # the donor was adopted

    def test_flags_that_do_not_match_are_not_saved_in_the_donor(self):
        donor = self.plain_donor("wt-j")
        new = self.new_root("wt-k")
        restore.restore(TOOLCHAIN, donor, new, ["-Xswiftc", "-DEXTRA"], log=quiet)
        self.assertIsNone(flags.load(donor))

    def test_restore_refuses_a_path_of_another_length(self):
        e = os.path.join(self.base, "wt-eee")
        write_package(e)
        with self.assertRaises(restore.RestoreError):
            restore.restore(TOOLCHAIN, self.a, e, log=quiet)


@unittest.skipUnless(SLOW, "set NAP_SLOW=1 (needs macOS and Swift)")
class AnyToolchain(unittest.TestCase):
    """What must hold with every Swift version that nap meets."""

    def test_the_hash_formula_matches_a_plain_build(self):
        # A plain build has no hashing flag. The arguments hash does not depend on it.
        base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        root = os.path.join(base, "wt-p")
        write_package(root)
        r = subprocess.run(["swift", "build", "--package-path", root, "--build-tests"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        result = doctor.doctor(root)
        self.assertTrue(result)
        self.assertEqual({status for _, status in result}, {"match"}, result)

    def test_a_release_build_has_no_incremental_compile_command(self):
        # This is why nap refuses a release donor. If it fails, a restore can save something there now.
        base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        a, b = os.path.join(base, "wt-a"), os.path.join(base, "wt-b")
        write_package(a)
        write_package(b)
        r = swift_build.build(TOOLCHAIN, a, ["-c", "release"], build_tests=False, capture=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        path = manifest.manifest_path(a, "release")
        self.assertIn("-whole-module-optimization", read(path, "r"))
        self.assertEqual(list(manifest.compile_commands(path)), [])
        with self.assertRaisesRegex(restore.RestoreError, "has no Swift module"):
            restore.restore(TOOLCHAIN, a, b, log=quiet)

    def test_restore_without_file_hashing_skips_unchanged_files_and_builds_changed_ones(self):
        # The way for toolchains before Swift 6.3: copy the file times of unchanged files.
        base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        a, b = os.path.join(base, "wt-a"), os.path.join(base, "wt-b")
        write_package(a)
        toolchain = Toolchain(hashing=False)
        r = swift_build.build(toolchain, a, capture=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(flags.HASHING_FLAG, flags.load(a)[1])
        # b is written later, so all its files have new file times, like a fresh git checkout
        write_package(b, {"Sources/Tiny/B.swift": "public func b() -> Int { 3 }\n"})
        result = restore.restore(toolchain, a, b, log=quiet)
        self.assertEqual({s for _, s in result}, {"patched"})
        r = swift_build.build(toolchain, b, capture=True, extra=VERBOSE)
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertNotIn("different arguments", out)
        self.assertRegex(out, r"Skipping input:.*A\.swift")
        self.assertRegex(out, r"Scheduling changed input.*B\.swift")
        self.assertEqual(run_tool(b), "4")  # 1 + 3: the changed file is in the binary


# Runs a restore that kills itself at the step STEP. SIGKILL cannot be caught, so no cleanup runs.
KILLED_RESTORE = """
import os, signal, sys
from nap.swift import restore
from nap.swift.toolchain import Toolchain
TOOLCHAIN = Toolchain()
step, old, new = sys.argv[1:]

def kill(*args, **kwargs):
    os.kill(os.getpid(), signal.SIGKILL)

def half_a_record(path, **kwargs):  # `fix_hashes` calls `os.utime` after it wrote a record
    os.truncate(path, os.path.getsize(path) // 2)
    kill()

def in_fix_hashes(*args, **kwargs):
    restore.os.utime = half_a_record
    return fix_hashes(*args, **kwargs)

fix_hashes = restore.fix_hashes
if step == "relocate":
    restore.relocate.relocate = kill
elif step == "plan":
    TOOLCHAIN.plan = kill
elif step == "hashes":
    restore.fix_hashes = kill
elif step == "half a record":
    restore.fix_hashes = in_fix_hashes
restore.restore(TOOLCHAIN, old, new, log=lambda *_: None)
"""


@unittest.skipUnless(SLOW, "set NAP_SLOW=1 (needs macOS and Swift)")
class KilledRestore(unittest.TestCase):
    """After a kill at any step, the next command works and the result of the build is right."""

    @classmethod
    def setUpClass(cls):
        cls.base = os.path.realpath(tempfile.mkdtemp())
        cls.donor = os.path.join(cls.base, "wt-a")
        write_package(cls.donor)
        build(cls.donor)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def killed(self, step, name):
        """Kill a restore at STEP. Return the new worktree. Its `B.swift` differs from the one of the donor."""
        root = os.path.join(self.base, name)
        write_package(root, {"Sources/Tiny/B.swift": "public func b() -> Int { 3 }\n"})
        checkout = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        r = subprocess.run([sys.executable, "-c", KILLED_RESTORE, step, self.donor, root], cwd=checkout)
        self.assertEqual(r.returncode, -signal.SIGKILL)
        return root

    def test_before_build_appears_the_restore_can_run_again(self):
        root = self.killed("relocate", "wt-b")
        self.assertFalse(os.path.exists(os.path.join(root, ".build")))
        self.assertEqual({s for _, s in restore.restore(TOOLCHAIN, self.donor, root, log=quiet)}, {"patched"})
        build(root)
        self.assertEqual(run_tool(root), "4")  # 1 + 3: the changed file is in the binary

    def test_after_build_appears_a_build_works(self):
        for step, name in (("plan", "wt-c"), ("hashes", "wt-d"), ("half a record", "wt-e")):
            with self.subTest(step):
                root = self.killed(step, name)
                self.assertEqual(flags.load(root), flags.load(self.donor))
                build(root)
                self.assertEqual(run_tool(root), "4")
                self.assertEqual(files_with(self.donor, os.path.join(root, ".build")), 0)


@unittest.skipUnless(SLOW, "set NAP_SLOW=1 (needs macOS and Swift)")
class FolderNames(unittest.TestCase):
    """Folder names that SwiftPM changes when it makes the `-package-name`."""

    @classmethod
    def setUpClass(cls):
        cls.base = os.path.realpath(tempfile.mkdtemp())
        cls.donor = os.path.join(cls.base, "wt-a")
        write_package(cls.donor)
        build(cls.donor)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def test_a_restore_into_such_a_folder_patches_every_module(self):
        # SwiftPM gives these folders the package names wt_b, _t_b and wt_b.
        for name in ("wt.b", "1t-b", "Wt B"):
            with self.subTest(name=name):
                root = os.path.join(self.base, name)
                write_package(root)
                result = restore.restore(TOOLCHAIN, self.donor, root, log=quiet)
                self.assertTrue(result)
                self.assertEqual({s for _, s in result}, {"patched"}, result)

    def test_the_build_after_such_a_restore_does_not_start_again(self):
        root = os.path.join(self.base, "wt.c")
        write_package(root)
        restore.restore(TOOLCHAIN, self.donor, root, log=quiet)
        out = build(root, VERBOSE)
        self.assertNotIn("different arguments", out)
        self.assertRegex(out, r"Skipping input:.*A\.swift")


@unittest.skipUnless(SLOW, "set NAP_SLOW=1 (needs macOS and Swift)")
class NonAsciiRoot(unittest.TestCase):
    """A root path with a non-ASCII character in the part that both worktrees share."""

    @classmethod
    def setUpClass(cls):
        cls.base = os.path.realpath(tempfile.mkdtemp())
        os.makedirs(os.path.join(cls.base, "jörg"))
        cls.donor = os.path.join(cls.base, "jörg", "wt-a")
        write_package(cls.donor)
        build(cls.donor)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def test_the_root_in_module_files_is_replaced(self):
        new = os.path.join(self.base, "jörg", "wt-b")
        write_package(new)
        before = module_files_with(self.donor, os.path.join(self.donor, ".build"))
        self.assertGreater(before, 0)  # clang stores the root in its module files
        result = restore.restore(TOOLCHAIN, self.donor, new, log=quiet)
        self.assertEqual({s for _, s in result}, {"patched"}, result)
        self.assertEqual(module_files_with(self.donor, os.path.join(new, ".build")), 0)
        self.assertEqual(module_files_with(new, os.path.join(new, ".build")), before)

    def test_a_pair_with_a_non_ascii_character_in_the_part_that_differs_is_refused(self):
        new = os.path.join(self.base, "jörg", "wt-é")
        write_package(new)
        with self.assertRaises(restore.RestoreError):
            restore.restore(TOOLCHAIN, self.donor, new, log=quiet)
        self.assertFalse(os.path.exists(os.path.join(new, ".build")))


@unittest.skipUnless(SLOW, "set NAP_SLOW=1 (needs macOS and Swift)")
class SiblingFolder(unittest.TestCase):
    """A dependency in a folder next to the donor, whose name starts with the donor's name: `wt-a lib`."""

    @classmethod
    def setUpClass(cls):
        cls.base = os.path.realpath(tempfile.mkdtemp())
        cls.lib = os.path.join(cls.base, "wt-a lib")
        write_files(cls.lib, LIBRARY)
        cls.donor = os.path.join(cls.base, "wt-a")
        write_package(cls.donor, USES_LIBRARY)
        build(cls.donor)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def test_paths_in_the_sibling_folder_are_not_changed(self):
        new = os.path.join(self.base, "wt-b")
        write_package(new, USES_LIBRARY)
        donor_build, new_build = os.path.join(self.donor, ".build"), os.path.join(new, ".build")
        before = (files_with(self.lib, donor_build), module_files_with(self.lib, donor_build))
        self.assertGreater(min(before), 0)  # the build stores the library's path in bytes and in module files
        result = restore.restore(TOOLCHAIN, self.donor, new, log=quiet)
        self.assertEqual({s for _, s in result}, {"patched"}, result)
        self.assertEqual((files_with(self.lib, new_build), module_files_with(self.lib, new_build)), before)
        wrong = os.path.join(self.base, "wt-b lib")
        self.assertEqual((files_with(wrong, new_build), module_files_with(wrong, new_build)), (0, 0))
        out = build(new, VERBOSE)
        self.assertRegex(out, r"Skipping input:.*A\.swift")


@unittest.skipUnless(SLOW, "set NAP_SLOW=1 (needs macOS and Swift)")
class DependencyIdentity(unittest.TestCase):
    """A path dependency that gets a new identity in the new worktree.

    The build must compile that module again. See docs/design.md ("The check that makes it safe").
    """

    @classmethod
    def setUpClass(cls):
        cls.base = os.path.realpath(tempfile.mkdtemp())
        write_files(os.path.join(cls.base, "lib-one"), SWIFT_LIBRARY)
        write_files(os.path.join(cls.base, "lib-two"), SWIFT_LIBRARY)  # the same module, in another folder
        cls.donor = os.path.join(cls.base, "wt-a")
        write_package(cls.donor, uses_swift_library("lib-one"))
        build(cls.donor)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def restored_build(self, name, dependency):
        root = os.path.join(self.base, name)
        write_package(root, uses_swift_library(dependency))
        restore.restore(TOOLCHAIN, self.donor, root, log=quiet)
        return build(root, VERBOSE)

    def test_a_dependency_with_the_same_identity_is_not_compiled_again(self):
        # The control: without it, the next test could pass because every restore compiles the dependency again.
        out = self.restored_build("wt-b", "lib-one")
        self.assertRegex(out, r"Skipping input:.*Lib\.swift")

    def test_a_dependency_with_a_new_identity_is_compiled_again(self):
        out = self.restored_build("wt-c", "lib-two")
        self.assertNotRegex(out, r"Skipping input:.*Lib\.swift")
        self.assertRegex(out, r"Compiling.*Lib\.swift")
        self.assertRegex(out, r"Skipping input:.*A\.swift")  # the module of the root package is still reused


@unittest.skipUnless(SLOW and shutil.which("git"), "set NAP_SLOW=1 (needs macOS, Swift and git)")
class GitDependency(unittest.TestCase):
    """A dependency from a git URL.

    SwiftPM makes the files of its checkout read-only. `.git/config` holds the root, so `restore` must patch it.
    """

    @classmethod
    def setUpClass(cls):
        cls.base = os.path.realpath(tempfile.mkdtemp())
        cls.urls = {}
        for name in ("lib-one", "lib-two"):  # the same module, in two repositories
            origin = os.path.join(cls.base, "origin", name)
            write_files(origin, SWIFT_LIBRARY)
            git(origin, "init", "-q", "-b", "main")
            git(origin, "add", ".")
            git(origin, "commit", "-q", "-m", "lib")
            git(origin, "tag", "1.0.0")
            cls.urls[name] = "file://" + origin
        cls.donor = os.path.join(cls.base, "wt-a")
        write_package(cls.donor, uses_swift_library("lib-one", cls.urls["lib-one"]))
        build(cls.donor)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def restored(self, name, dependency):
        root = os.path.join(self.base, name)
        write_package(root, uses_swift_library(dependency, self.urls[dependency]))
        restore.restore(TOOLCHAIN, self.donor, root, log=quiet)
        return root

    def test_the_checkout_is_patched_and_keeps_its_mode_and_the_dependency_is_reused(self):
        root = self.restored("wt-b", "lib-one")
        config = os.path.join(".build", "checkouts", "lib-one", ".git", "config")
        donor_mode = stat.S_IMODE(os.stat(os.path.join(self.donor, config)).st_mode)
        self.assertFalse(donor_mode & stat.S_IWUSR)  # If SwiftPM stops doing this, the test checks nothing.
        text = read(os.path.join(root, config))
        self.assertIn(os.fsencode(root), text)
        self.assertNotIn(os.fsencode(self.donor), text)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(root, config)).st_mode), donor_mode)
        out = build(root, VERBOSE)
        self.assertRegex(out, r"Skipping input:.*A\.swift")
        self.assertRegex(out, r"Skipping input:.*Lib\.swift")

    def test_a_dependency_with_a_new_identity_is_compiled_again(self):
        # The check of DependencyIdentity, with a git dependency: its source paths are in `.build/checkouts/NAME`.
        root = self.restored("wt-c", "lib-two")
        out = build(root, VERBOSE)
        self.assertNotRegex(out, r"Skipping input:.*Lib\.swift")
        self.assertRegex(out, r"Compiling.*Lib\.swift")
        self.assertRegex(out, r"Skipping input:.*A\.swift")

    def test_an_edited_dependency_with_a_new_identity_and_the_same_source_paths_is_compiled_again(self):
        # The donor has the dependency in edit mode, and the new worktree has a path dependency on the same folder (#33).
        # If the build skips the module, a later change in the dependency can make it fail (see docs/design.md).
        edited = os.path.join(self.base, "lib-two")
        write_files(edited, SWIFT_LIBRARY)
        donor, root = os.path.join(self.base, "wt-d"), os.path.join(self.base, "wt-e")
        write_package(donor, uses_swift_library("lib-one", self.urls["lib-one"]))
        r = subprocess.run(["swift", "package", "--package-path", donor, "edit", "lib-one", "--path", edited],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        build(donor)
        write_package(root, uses_swift_library("lib-two"))
        restore.restore(TOOLCHAIN, donor, root, log=quiet)
        out = build(root, VERBOSE)
        self.assertNotRegex(out, r"Skipping input:.*Lib\.swift")
        self.assertRegex(out, r"Compiling.*Lib\.swift")
        self.assertRegex(out, r"Skipping input:.*A\.swift")  # the module of the root package is still reused


@unittest.skipUnless(SLOW and HASHING and shutil.which("git"), "set NAP_SLOW=1 (needs macOS, Swift 6.3 or newer and git)")
class DonorWorkflow(unittest.TestCase):
    """A donor on `main` with a remote: `new` and `refresh`."""

    @classmethod
    def setUpClass(cls):
        cls.base = os.path.realpath(tempfile.mkdtemp())
        cls.remote = os.path.join(cls.base, "origin.git")
        subprocess.run(["git", "init", "--bare", "-b", "main", cls.remote], capture_output=True, check=True)
        cls.donor = os.path.join(cls.base, "wt-donor")
        subprocess.run(["git", "init", "-b", "main", cls.donor], capture_output=True, check=True)
        write_package(cls.donor)
        with open(os.path.join(cls.donor, ".gitignore"), "w") as f:
            f.write(".build/\n")
        git(cls.donor, "add", ".")
        git(cls.donor, "commit", "-m", "first")
        git(cls.donor, "remote", "add", "origin", cls.remote)
        git(cls.donor, "push", "origin", "main")
        build(cls.donor)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def test_new_makes_a_worktree_of_the_right_length_with_a_valid_build(self):
        from nap import worktree

        path = worktree.new_worktree(TOOLCHAIN, self.donor, "feature/login", log=quiet)
        self.assertEqual(len(path), len(self.donor))
        self.assertEqual(git(path, "rev-parse", "--abbrev-ref", "HEAD"), "feature/login")
        self.assertEqual(git(path, "rev-parse", "HEAD"), git(self.donor, "rev-parse", "HEAD"))
        self.assertEqual({s for _, s in doctor.doctor(path)}, {"match"})
        out = build(path, VERBOSE)
        self.assertNotIn("different arguments", out)
        self.assertRegex(out, r"Skipping input:.*A\.swift")
        self.assertNotRegex(out, r"Scheduling changed input.*A\.swift")

    def test_refresh_moves_the_donor_to_the_latest_main_and_builds(self):
        from nap import worktree

        other = os.path.join(self.base, "other")
        subprocess.run(["git", "clone", self.remote, other], capture_output=True, check=True)
        with open(os.path.join(other, "Sources/Tiny/B.swift"), "w") as f:
            f.write("public func b() -> Int { 5 }\n")
        git(other, "commit", "-am", "change b")
        git(other, "push", "origin", "main")
        self.assertEqual(worktree.refresh(TOOLCHAIN, self.donor, log=quiet), 0)
        self.assertEqual(git(self.donor, "rev-parse", "HEAD"), git(other, "rev-parse", "HEAD"))
        self.assertEqual(run_tool(self.donor), "6")  # 1 + 5

    def test_refresh_refuses_a_dirty_donor(self):
        from nap import worktree

        path = os.path.join(self.donor, "Sources/Tiny/A.swift")
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:
            f.write(text + "// local change\n")
        try:
            with self.assertRaises(worktree.WorktreeError):
                worktree.refresh(TOOLCHAIN, self.donor, log=quiet)
        finally:
            git(self.donor, "checkout", "--", "Sources/Tiny/A.swift")


if __name__ == "__main__":
    unittest.main()
