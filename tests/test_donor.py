"""The checks of a Swift donor: each one, their order, and the same answer from `restore` and `status`.

No Swift is needed. `test_cargo_restore.py` tests the checks of a cargo project.
"""
import contextlib
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from nap import donor, status
from nap.swift import donor as swift_donor, flags, restore
from nap.swift.toolchain import ToolchainError

from .fake_toolchain import FakeToolchain
from .util import warnings_in, write

HASHING_FLAG = "-enable-incremental-file-hashing"


def write_manifest(root, *extra, configuration="debug"):
    """A manifest with one Swift module compile. EXTRA are more arguments for it."""
    # SwiftPM writes these words. `test_integration.py` checks the release one with a real build.
    mode = "-whole-module-optimization" if configuration == "release" else "-incremental"
    args = ["/t/swiftc", "-module-name", "M", "-output-file-map", "/x/map.json", mode] + list(extra)
    os.makedirs(os.path.join(root, ".build"), exist_ok=True)
    write(os.path.join(root, ".build", configuration + ".yaml"),
          'commands:\n  "C.M":\n    args: %s\n' % json.dumps(args), "w")


@contextlib.contextmanager
def other_volume(folder):
    """Inside the block, FOLDER and all that is in it are on another volume."""
    real_stat = os.stat

    def stat(path, *args, **kwargs):
        result = real_stat(path, *args, **kwargs)
        if isinstance(path, str) and (path + "/").startswith(folder + "/"):
            fields = list(result[:10])
            fields[2] += 1  # st_dev
            return os.stat_result(fields)
        return result
    with mock.patch.object(os, "stat", side_effect=stat):
        yield


class BuildProblem(unittest.TestCase):
    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, True)
        self.build = os.path.join(self.base, ".build")

    def test_a_real_folder_is_fine(self):
        os.makedirs(self.build)
        for role in ("OLD", "NEW"):
            self.assertIsNone(donor.build_problem(self.build, role))

    def test_a_folder_that_does_not_exist_is_not_a_symlink_problem(self):
        for role in ("OLD", "NEW"):
            self.assertIsNone(donor.build_problem(self.build, role))

    def test_a_symlink_to_a_folder_is_a_problem_and_the_text_names_the_link(self):
        os.makedirs(os.path.join(self.base, "elsewhere"))
        os.symlink(os.path.join(self.base, "elsewhere"), self.build)
        self.assertEqual(donor.build_problem(self.build, "OLD"), "%s is a symlink. Use a real folder." % self.build)

    def test_the_advice_for_new_is_to_remove_the_link(self):
        # A real folder in NEW is no help: `restore` refuses a NEW that has a `.build` folder.
        os.symlink(os.path.join(self.base, "nowhere"), self.build)
        self.assertEqual(
            donor.build_problem(self.build, "NEW"),
            "%s is a symlink. Remove the link, not the folder behind it. "
            "If a branch tracks the link, remove it from the branch." % self.build,
        )

    def test_a_symlink_to_nothing_is_a_problem(self):
        os.symlink(os.path.join(self.base, "nowhere"), self.build)
        self.assertIn("symlink", donor.build_problem(self.build, "OLD"))

    def test_a_trailing_slash_does_not_hide_a_symlink(self):
        os.makedirs(os.path.join(self.base, "elsewhere"))
        os.symlink(os.path.join(self.base, "elsewhere"), self.build)
        for suffix in ("/", "//"):
            self.assertIn("symlink", donor.build_problem(self.build + suffix, "OLD"))


class WithFolders(unittest.TestCase):
    """OLD is a good donor for NEW. Each test breaks something."""

    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, True)
        self.old, self.new = os.path.join(self.base, "wt-a"), os.path.join(self.base, "wt-b")
        write_manifest(self.old, HASHING_FLAG)
        flags.save(self.old, flags.Settings(True, []))
        os.makedirs(self.new)

    def check(self, new=None, **kwargs):
        kwargs.setdefault("hashing", True)
        return swift_donor.check(self.old, new or self.new, **kwargs)

    def assertProblems(self, verdict, *parts):
        """The verdict has exactly one problem for each of PARTS, in this order. Each problem holds its part."""
        texts = [f.text for f in verdict.findings if f.effect != donor.NOTE]
        self.assertEqual(len(texts), len(parts), texts)
        for text, part in zip(texts, parts):
            self.assertIn(part, text)

    # Ways to break the folders.

    def link_old_build(self, target_exists=True):
        elsewhere = os.path.join(self.base, "elsewhere")
        os.rename(os.path.join(self.old, ".build"), elsewhere)
        if not target_exists:
            shutil.rmtree(elsewhere)
        os.symlink(elsewhere, os.path.join(self.old, ".build"))

    def remove_old_build(self):
        shutil.rmtree(os.path.join(self.old, ".build"))

    def remove_old(self):
        shutil.rmtree(self.old)

    def link_new_build(self):
        os.symlink(os.path.join(self.base, "nowhere"), os.path.join(self.new, ".build"))  # a link to nothing

    def remove_new(self):
        os.rmdir(self.new)

    def make_new_build(self):
        os.makedirs(os.path.join(self.new, ".build"))

    def use_a_longer_new(self):
        self.new += "b"
        os.makedirs(self.new)

    def remove_flags(self):
        os.remove(flags.path(self.old))

    def remove_manifest(self):
        os.remove(os.path.join(self.old, ".build", "debug.yaml"))

    def empty_manifest(self):
        write(os.path.join(self.old, ".build", "debug.yaml"), "commands:\n", "w")

    def build_without_hashing(self):
        write_manifest(self.old)

    def build_for_release(self):
        write_manifest(self.old, HASHING_FLAG, configuration="release")  # `debug.yaml` stays: an old debug build
        flags.save(self.old, flags.Settings(True, ["-c", "release"]))


class EachCheck(WithFolders):
    def test_a_good_donor_has_no_findings(self):
        verdict = self.check()
        self.assertEqual(verdict.findings, [])
        self.assertIsNone(verdict.error())
        self.assertEqual(verdict.warnings(), [])

    def test_the_same_folder(self):
        self.assertProblems(self.check(new=self.old), "OLD and NEW are the same folder")

    def test_the_same_folder_through_a_link(self):
        link = os.path.join(self.base, "link")
        os.symlink(self.old, link)
        self.assertProblems(self.check(new=link), "OLD and NEW are the same folder")

    def test_a_link_in_old_hides_the_problems_that_it_causes(self):
        # Behind a link to nothing, the flags and the manifest are missing. The advice "build it" would be wrong.
        for target_exists in (True, False):
            with self.subTest(target_exists=target_exists):
                self.setUp()
                self.link_old_build(target_exists)
                self.assertProblems(self.check(), "%s/.build is a symlink. Use a real folder." % self.old)

    def test_a_missing_build_folder_is_one_problem(self):
        self.remove_old_build()
        self.assertProblems(self.check(), "There is no build folder %s/.build" % self.old)

    def test_a_file_in_place_of_old_is_a_problem(self):
        self.remove_old()
        write(self.old, "x", "w")
        self.assertProblems(self.check(), "There is no build folder")

    def test_a_link_in_new_has_other_advice(self):
        self.link_new_build()
        self.assertProblems(self.check(), "%s/.build is a symlink. Remove the link" % self.new)

    def test_new_must_be_a_folder(self):
        self.remove_new()
        self.assertProblems(self.check(), "%s is not a folder" % self.new)

    def test_new_must_have_no_build_folder(self):
        self.make_new_build()
        self.assertProblems(self.check(), "%s/.build exists already" % self.new)

    def test_paths_of_another_length(self):
        self.use_a_longer_new()
        self.assertProblems(self.check(), "the root paths differ in length")

    def test_paths_are_measured_in_bytes(self):
        new = os.path.join(self.base, "wt-é")  # 4 characters like "wt-a", but 5 bytes
        os.makedirs(new)
        self.assertProblems(self.check(new=new), "the root paths differ in length")

    def test_old_needs_saved_flags_or_given_flags(self):
        self.remove_flags()
        self.assertProblems(self.check(), "no saved flags")
        self.assertEqual(self.check(given=["-Xswiftc", "-DX"]).findings, [])

    def test_a_missing_manifest(self):
        self.remove_manifest()
        self.assertProblems(self.check(), "debug.yaml does not exist")

    def test_a_manifest_without_swift_compile_commands(self):
        self.empty_manifest()
        self.assertProblems(self.check(), "%s has no Swift module that compiles file by file" % self.old)

    def test_the_hashing_flag_is_needed_only_if_the_toolchain_knows_it(self):
        self.build_without_hashing()
        self.assertProblems(self.check(hashing=True), "OLD was built without " + HASHING_FLAG)
        self.assertEqual(self.check(hashing=False).findings, [])

    def test_a_release_build_is_refused_with_a_true_message(self):
        self.build_for_release()
        self.assertProblems(self.check(), "%s has no Swift module that compiles file by file" % self.old)

    def test_given_release_flags_count_too(self):
        self.build_for_release()
        self.remove_flags()
        self.assertProblems(self.check(given=["--configuration", "release"]), "has no Swift module")

    def test_other_volumes_are_a_warning(self):
        with other_volume(self.new):
            verdict = self.check()
        self.assertIsNone(verdict.error())
        self.assertEqual(len(verdict.warnings()), 1)
        self.assertIn("different volumes", verdict.warnings()[0])


class PlannedFolder(WithFolders):
    """`nap new` asks before NEW exists."""

    def test_a_missing_folder_is_no_problem(self):
        self.remove_new()
        self.assertEqual(self.check(new_exists=False).findings, [])


class NextStep(WithFolders):
    """Each problem ends with its next step. The skill tells an agent to follow it."""

    def test_the_next_step_of_each_problem(self):
        for break_it, step in (
            (self.link_old_build, "Use a real folder."),
            (self.remove_old_build, "Build OLD with `nap build {old}`."),
            (self.link_new_build, "If a branch tracks the link, remove it from the branch."),
            (self.remove_new, "Make the worktree first."),
            (self.make_new_build, "Build NEW with `nap build {new}`."),
            (self.use_a_longer_new, "`nap new` makes such a worktree."),
            (self.remove_flags, "or give the flags to `nap restore` after `--`."),
            (self.remove_manifest, "Build OLD with `nap build {old}`."),
            (self.empty_manifest, "`nap build {old} -- FLAGS` (`-c debug` if it has none)."),
            (self.build_without_hashing, "Build OLD again with `nap build {old}`."),
            (self.build_for_release, "`nap build {old} -- FLAGS` (`-c debug` if it has none)."),
        ):
            with self.subTest(break_it.__name__):
                self.setUp()
                break_it()
                text = self.check().findings[0].text
                self.assertTrue(text.endswith(step.format(old=self.old, new=self.new)), text)


class Order(WithFolders):
    def test_the_order_of_the_checks(self):
        self.use_a_longer_new()
        self.make_new_build()
        self.remove_flags()
        self.build_without_hashing()
        with other_volume(self.new):
            verdict = self.check()
        self.assertProblems(verdict, "exists already", "differ in length", "no saved flags", "built without")
        self.assertEqual(verdict.findings[-1].effect, donor.NOTE)

    def test_the_build_folder_of_old_comes_first(self):
        self.link_old_build()
        self.use_a_longer_new()
        self.link_new_build()
        self.assertProblems(self.check(), "Use a real folder", "Remove the link", "differ in length")


class Force(WithFolders):
    def test_force_skips_only_the_problems_of_the_manifest(self):
        for break_it, effect in (
            (self.link_old_build, donor.WRONG),
            (self.remove_old_build, donor.WRONG),
            (self.link_new_build, donor.WRONG),
            (self.remove_new, donor.WRONG),
            (self.make_new_build, donor.WRONG),
            (self.use_a_longer_new, donor.WRONG),
            (self.remove_flags, donor.WRONG),
            (self.remove_manifest, donor.SLOW),
            (self.empty_manifest, donor.SLOW),
            (self.build_without_hashing, donor.SLOW),
            (self.build_for_release, donor.SLOW),
        ):
            with self.subTest(break_it.__name__):
                self.setUp()
                break_it()
                verdict = self.check()
                self.assertEqual([f.effect for f in verdict.findings], [effect])
                self.assertEqual("--force" in verdict.error(), effect == donor.SLOW)
                if effect == donor.SLOW:
                    self.assertIsNone(verdict.error(force=True))
                    self.assertEqual(verdict.warnings(force=True), [verdict.findings[0].text])
                else:
                    self.assertEqual(verdict.error(force=True), verdict.error())
                    self.assertEqual(verdict.warnings(force=True), [])

    def test_the_error_does_not_suggest_force_if_force_does_not_help(self):
        self.remove_flags()
        self.remove_manifest()
        error = self.check().error()
        self.assertIn("no saved flags", error)
        self.assertIn("debug.yaml does not exist", error)
        self.assertNotIn("--force", error)


class SameAnswer(WithFolders):
    """`status` prints a PROBLEM exactly when `restore` stops, in the same words and the same order."""

    def restore_error(self, **kwargs):
        """The error of `restore`. A restore that gets past the checks stops at the clone."""
        with self.assertRaises((restore.RestoreError, ToolchainError)) as cm:
            restore.restore(FakeToolchain(fail="clone"), self.old, self.new, **kwargs)
        return str(cm.exception)

    def status(self):
        return status.status(FakeToolchain(), self.old, self.new)

    def test_a_good_donor(self):
        self.assertEqual(self.status(), ["ok: `nap restore` can use this donor"])
        self.assertEqual(self.restore_error(log=lambda *_: None), "copying %s/.build failed (exit code 1)" % self.old)

    def test_a_bad_donor_or_folder(self):
        for break_it in (
            [self.link_old_build],
            [self.remove_old_build],
            [self.remove_old],
            [self.link_new_build],
            [self.remove_new],
            [self.make_new_build],
            [self.use_a_longer_new],
            [self.remove_flags],
            [self.remove_manifest],
            [self.empty_manifest],
            [self.build_without_hashing],
            [self.build_for_release],
            [self.use_a_longer_new, self.make_new_build, self.remove_flags, self.remove_manifest],
        ):
            with self.subTest([b.__name__ for b in break_it]):
                self.setUp()
                for b in break_it:
                    b()
                lines = self.status()
                self.assertFalse([line for line in lines if line.startswith("ok:")], lines)
                problems = [line[len("PROBLEM: "):] for line in lines if line.startswith("PROBLEM: ")]
                error = self.restore_error(log=self.fail)
                self.assertEqual("\n".join(problems), error.replace("\nUse --force to go on.", ""))

    def test_the_same_folder(self):
        self.new = self.old
        text = "OLD and NEW are the same folder: %s. Give another folder as NEW." % self.old
        self.assertEqual(self.status(), ["PROBLEM: " + text])
        self.assertEqual(self.restore_error(), text)

    def test_other_volumes_are_a_warning_in_both(self):
        lines = []
        with other_volume(self.new):
            in_status = self.status()
            self.restore_error(log=lines.append)
        self.assertEqual(len(warnings_in(lines)), 1, lines)
        self.assertEqual(in_status, warnings_in(lines) + ["ok: `nap restore` can use this donor"])


if __name__ == "__main__":
    unittest.main()
