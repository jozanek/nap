"""What nap knows about a cargo project: the build folder, the locks, the own packages and the settings."""
import fcntl
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from nap.cargo import project

from . import cargo_fake as fake
from .util import hide_cargo_settings, put


class WithFolder(unittest.TestCase):
    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, True)

    def path(self, *parts):
        return os.path.join(self.base, *parts)


class IsProject(WithFolder):
    def test_a_folder_that_is_also_a_swift_package_is_no_cargo_project(self):
        self.assertFalse(project.is_project(self.base))
        put(self.path("Cargo.toml"))
        self.assertTrue(project.is_project(self.base))
        put(self.path("Package.swift"))
        self.assertFalse(project.is_project(self.base))


class BuildFolder(WithFolder):
    def test_a_profile_is_a_folder_with_the_lock_of_cargo(self):
        root = self.path("odd [name]*")  # these characters have a meaning in a glob pattern
        for profile in ("release", "debug", "aarch64-apple-darwin/debug"):
            fake.make_build(root, profile)
        target = os.path.join(root, "target")
        put(os.path.join(target, "doc", "index.html"))
        self.assertEqual(project.profiles(target), [
            os.path.join(target, name) for name in ("debug", "release", "aarch64-apple-darwin/debug")])
        self.assertEqual(len(project.cargo_locks(target)), 6)

    def test_there_is_no_profile_without_a_build(self):
        self.assertEqual(project.profiles(self.path("target")), [])

    def test_only_the_units_of_the_given_packages_are_deleted(self):
        for old_layout in (False, True):
            with self.subTest(old_layout=old_layout):
                root = self.path("old" if old_layout else "new")
                target = os.path.join(root, "target")
                fake.make_build(root, old_layout=old_layout)
                before = fake.files(target)
                project.delete_units(target, {"app", "helper"})
                units = {name for name in before if name.startswith(("debug/build/", "debug/.fingerprint/"))}
                self.assertEqual(before - fake.files(target), {name for name in units if "/dep" not in name})

    def test_a_package_whose_name_starts_with_the_name_of_an_own_one_stays(self):
        target = self.path("target")
        for name in (".cargo-lock", "build/app-extra/%s/x" % fake.HASH, ".fingerprint/app-extra-%s/x" % fake.HASH):
            put(os.path.join(target, "debug", name))
        before = fake.files(target)
        project.delete_units(target, {"app"})
        self.assertEqual(fake.files(target), before)


class OwnPackages(WithFolder):
    def test_a_package_without_a_source_is_an_own_one(self):
        put(self.path("a", "Cargo.lock"), fake.LOCK)
        put(self.path("b", "Cargo.lock"), '[[package]]\nname = "new-one"\nversion = "0.1.0"\n')
        self.assertEqual(project.own_packages(self.path("a")), {"app", "helper"})
        self.assertEqual(project.own_packages(self.path("a"), self.path("b")), {"app", "helper", "new-one"})

    def test_an_unused_patch_is_no_package_of_the_build(self):
        put(self.path("Cargo.lock"), fake.LOCK + '\n[[patch.unused]]\nname = "other"\nversion = "0.1.0"\n')
        self.assertEqual(project.own_packages(self.base), {"app", "helper"})

    def test_a_missing_lock_file_names_none(self):
        self.assertEqual(project.own_packages(self.base), set())


class Locks(WithFolder):
    def setUp(self):
        super().setUp()
        self.one, self.two = put(self.path("one")), put(self.path("two"))
        self.lines = []

    def other_process(self, path, kind):
        """Hold a lock on PATH. A second open file of this process counts like another process."""
        f = os.open(path, os.O_RDONLY)
        self.addCleanup(os.close, f)
        fcntl.flock(f, kind)
        return f

    def is_free(self, path):
        with open(path) as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            return True

    def wait_for(self, condition):
        end = time.time() + 10
        while not condition():
            self.assertLess(time.time(), end, "this takes too long")
            time.sleep(0.005)

    def test_two_readers_do_not_wait(self):
        self.other_process(self.one, fcntl.LOCK_SH)
        with project.locked([self.one, self.two], exclusive=False, log=self.fail):  # a wait starts with a log line
            self.assertFalse(self.is_free(self.two))
        self.assertTrue(self.is_free(self.two))

    def test_a_folder_can_have_a_lock_too(self):
        with project.locked([self.base], exclusive=True, log=self.fail):
            f = os.open(self.base, os.O_RDONLY)
            self.addCleanup(os.close, f)
            with self.assertRaises(BlockingIOError):
                fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)

    def test_without_a_wait_a_busy_lock_is_an_error_and_no_lock_stays(self):
        self.other_process(self.two, fcntl.LOCK_SH)
        with self.assertRaisesRegex(project.Busy, "another cargo or nap command runs in " + self.base):
            with project.locked([self.one, self.two], exclusive=True, log=self.fail, wait=False):
                self.fail("we do not have the lock")
        self.assertTrue(self.is_free(self.one))

    def test_a_writer_waits_and_holds_no_other_lock_meanwhile(self):
        other = self.other_process(self.two, fcntl.LOCK_SH)
        held = []

        def work():
            with project.locked([self.one, self.two], exclusive=True, log=self.lines.append):
                held.append((self.is_free(self.one), self.is_free(self.two)))

        thread = threading.Thread(target=work)
        thread.start()
        self.wait_for(lambda: self.lines)
        self.assertEqual(self.lines, ["waiting for another cargo or nap command in " + self.base])
        self.wait_for(lambda: self.is_free(self.one))
        self.assertEqual(held, [])
        fcntl.flock(other, fcntl.LOCK_UN)
        thread.join(10)
        self.assertEqual(held, [(False, False)])


class Settings(WithFolder):
    """The config files of cargo."""

    def setUp(self):
        super().setUp()
        hide_cargo_settings(self, self.path("home"))
        self.root = self.path("worktrees", "app")
        os.makedirs(self.root)

    def test_the_nearest_wrapper_wins(self):
        self.assertEqual(project.rustc_wrapper(self.root), "")
        for path, value in (
            (("home", "config.toml"), "home"),
            (("worktrees", ".cargo", "config.toml"), "parent"),
            (("worktrees", "app", ".cargo", "config.toml"), "project"),
            (("worktrees", "app", ".cargo", "config"), "old file name"),  # cargo prefers it if both are there
            (("worktrees", "app", ".cargo", "config"), ""),  # an empty value means: no wrapper
        ):
            with self.subTest(value):
                put(self.path(*path), '[build]\nrustc-wrapper = "%s"\n' % value)
                self.assertEqual(project.rustc_wrapper(self.root), value)
        for name in ("CARGO_BUILD_RUSTC_WRAPPER", "RUSTC_WRAPPER"):
            with mock.patch.dict(os.environ, {name: name}):
                self.assertEqual(project.rustc_wrapper(self.root), name)

    def test_ways_to_write_the_setting(self):
        for text, value in (
            ("[build]\nrustc-wrapper = 'x'  # a comment\n", "x"),
            ('build.rustc-wrapper="x"\n', "x"),
            ('build = { rustc-wrapper = "x" }\n', "x"),
            ('[build]\n# rustc-wrapper = "x"\n', ""),
            ('[build]\njobs = 4  # rustc-wrapper = "x"\n', ""),
            ('[build]\nrustc-workspace-wrapper = "x"\n', ""),
        ):
            with self.subTest(text):
                put(self.path("worktrees", "app", ".cargo", "config.toml"), text)
                self.assertEqual(project.rustc_wrapper(self.root), value)

    def test_our_wrapper_can_be_in_any_folder(self):
        # The donor can be built with nap from another folder. Its wrapper does the same.
        for value, ours in ((project.WRAPPER, True), ("/other/nap-rustc", True), ("/bin/sccache", False), ("", False)):
            with mock.patch.dict(os.environ, RUSTC_WRAPPER=value):
                self.assertEqual(project.uses_our_wrapper(self.root), ours)

    def test_only_a_vendor_folder_in_the_project_counts(self):
        text = '[source.crates-io]\nreplace-with = "v"\n[source.v]\ndirectory = "%s"\n'
        config = self.path("worktrees", "app", ".cargo", "config.toml")
        self.assertIsNone(project.vendor_folder(self.root))
        for value, folder in (("vendor", self.path("worktrees", "app", "vendor")), (self.path("elsewhere"), None)):
            put(config, text % value)
            self.assertEqual(project.vendor_folder(self.root), folder)


del WithFolder  # else unittest runs it too

if __name__ == "__main__":
    unittest.main()
