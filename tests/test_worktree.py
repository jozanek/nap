import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from nap import worktree
from nap.cargo import build as cargo_build, restore as cargo_restore
from nap.restore import RestoreError
from nap.swift import build as swift_build, doctor, flags, restore as swift_restore
from nap.swift.manifest import manifest_path
from nap.swift.toolchain import ToolchainError

from . import cargo_fake
from .fake_toolchain import FakeToolchain
from .util import git, hide_cargo_settings, put, warnings_in, write

BUILT = flags.Settings(True, flags.HASHING)  # the settings of a donor that `nap build` made with no flags


class FitName(unittest.TestCase):
    def test_exact_length_for_all_branch_lengths(self):
        for branch in ["a", "fix", "feature/login-screen", "x" * 80, "fix/crash-ptt-image-export-share-alert"]:
            for length in (8, 12, 20, 33):
                self.assertEqual(len(worktree.fit_name(branch, length)), length, (branch, length))

    def test_a_branch_name_of_the_right_length_stays(self):
        self.assertEqual(worktree.fit_name("fix-12345", 9), "fix-12345")

    def test_slashes_become_dashes(self):
        self.assertTrue(worktree.fit_name("feature/login", 13).startswith("feature-login"))

    def test_short_name_is_padded_with_its_hash(self):
        name = worktree.fit_name("fix", 12)
        self.assertTrue(name.startswith("fix-"))
        self.assertEqual(name, worktree.fit_name("fix", 12))  # same input, same name

    def test_other_branches_get_other_names(self):
        self.assertNotEqual(worktree.fit_name("fix-a", 12), worktree.fit_name("fix-b", 12))
        self.assertNotEqual(worktree.fit_name("x" * 40 + "a", 12), worktree.fit_name("x" * 40 + "b", 12))

    def test_name_has_only_safe_characters(self):
        name = worktree.fit_name("a b/c:d*e", 20)
        self.assertRegex(name, r"^[A-Za-z0-9._-]+$")

    def test_the_error_for_a_long_parent_says_how_much_shorter_it_must_be(self):
        # With a parent that is longer than the folder of the donor, the room for the name is below 0.
        with self.assertRaisesRegex(worktree.WorktreeError, r"room for only 0\. .*--parent that is 11 characters shorter"):
            worktree.fit_name("fix", -3)

    def test_a_donor_name_that_is_too_short_is_refused(self):
        with self.assertRaises(worktree.WorktreeError):
            worktree.fit_name("fix", 5)


class WithDonor(unittest.TestCase):
    """A donor on `main` with a finished build, and a bare `origin`. No Swift is needed."""

    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, True)
        self.origin = os.path.join(self.base, "origin.git")
        git(self.base, "init", "-q", "--bare", "-b", "main", self.origin)
        self.donor = os.path.join(self.base, "wt-donor")
        git(self.base, "init", "-q", "-b", "main", self.donor)
        git(self.donor, "commit", "-q", "--allow-empty", "-m", "first")
        git(self.donor, "remote", "add", "origin", self.origin)
        git(self.donor, "push", "-q", "origin", "main")
        swift_build.build(FakeToolchain(), self.donor)

    def worktrees(self):
        return git(self.donor, "worktree", "list").splitlines()

    def branches(self):
        return git(self.donor, "branch", "--list", "--format=%(refname:short)").splitlines()

    def new_worktree(self, branch, fail=None, **kwargs):
        """Run `new` with a fake toolchain, `self.toolchain`. Its operation FAIL fails."""
        kwargs.setdefault("log", lambda *_: None)
        self.toolchain = FakeToolchain(fail=fail)
        return worktree.new_worktree(self.toolchain, self.donor, branch, **kwargs)


class WholeNew(WithDonor):
    """`new` and `refresh` from the first step to the last one."""

    def test_new_makes_a_worktree_with_a_restored_build(self):
        path = self.new_worktree("feature/login")
        self.assertEqual(len(self.worktrees()), 2)
        self.assertEqual(git(path, "rev-parse", "--abbrev-ref", "HEAD"), "feature/login")
        self.assertEqual(git(path, "rev-parse", "HEAD"), git(self.donor, "rev-parse", "HEAD"))
        self.assertEqual([call[0] for call in self.toolchain.calls], ["clone", "plan"])
        self.assertEqual(self.toolchain.calls[-1], ("plan", path, BUILT))
        self.assertEqual(flags.load(path), BUILT)
        self.assertEqual(doctor.doctor(path), [("M", "match")])

    def test_refresh_moves_the_donor_and_builds_it(self):
        git(self.donor, "commit", "-q", "--allow-empty", "-m", "second")
        git(self.donor, "push", "-q", "origin", "main")
        git(self.donor, "reset", "-q", "--hard", "HEAD~1")
        for fail, code in ((None, 0), ("build", 1)):
            with self.subTest(fail=fail):
                toolchain = FakeToolchain(fail=fail)
                self.assertEqual(worktree.refresh(toolchain, self.donor, log=lambda *_: None), code)
                self.assertEqual(toolchain.calls, [("build", self.donor, BUILT)])
                self.assertEqual(git(self.donor, "rev-parse", "HEAD"), git(self.origin, "rev-parse", "main"))


class NewWorktreeFailure(WithDonor):
    def failing_git(self, *failing):
        """A `git` that fails for the command that starts with FAILING, and runs every other command."""
        real_git = worktree.git

        def run(folder, *args):
            if args[: len(failing)] == failing:
                raise worktree.WorktreeError("git %s failed: simulated" % " ".join(args))
            return real_git(folder, *args)
        return mock.patch.object(worktree, "git", side_effect=run)

    def failed_restore(self, branch):
        """Run `new` with a plan that fails. Return the warnings of the rollback."""
        lines = []
        with self.assertRaisesRegex(ToolchainError, "planning the build"):  # the first error is the one we raise
            self.new_worktree(branch, fail="plan", log=lines.append)
        return warnings_in(lines)

    def test_a_failed_worktree_removal_keeps_the_new_branch_and_says_so(self):
        with self.failing_git("worktree", "remove"):
            warnings = self.failed_restore("feature/login")
        self.assertEqual(len(self.worktrees()), 2)
        self.assertEqual(self.branches(), ["feature/login", "main"])  # we delete the branch only after the worktree
        self.assertEqual(len(warnings), 2, warnings)
        self.assertIn(self.worktrees()[1].split()[0], warnings[0])  # the path of the new worktree
        self.assertIn("`git branch -D feature/login`", warnings[1])  # what the user must do

    def test_a_failed_branch_deletion_names_the_branch(self):
        with self.failing_git("branch", "-D"):
            warnings = self.failed_restore("feature/login")
        self.assertEqual(len(self.worktrees()), 1)
        self.assertEqual(self.branches(), ["feature/login", "main"])
        self.assertEqual(len(warnings), 2, warnings)
        self.assertIn("removed the new worktree", warnings[0])
        self.assertIn("could not delete the new branch", warnings[1])
        self.assertIn("feature/login", warnings[1])
        self.assertIn("simulated", warnings[1])

    def test_a_failed_worktree_removal_has_no_branch_warning_when_the_branch_existed(self):
        git(self.donor, "branch", "feature/login")
        with self.failing_git("worktree", "remove"):
            warnings = self.failed_restore("feature/login")
        self.assertEqual(len(warnings), 1, warnings)
        self.assertEqual(self.branches(), ["feature/login", "main"])

    def test_after_a_clean_rollback_the_same_command_works_again(self):
        warnings = self.failed_restore("feature/login")
        self.assertEqual(len(warnings), 1, warnings)  # only the line that says that the worktree is gone
        path = self.new_worktree("feature/login")
        self.assertTrue(os.path.isdir(path))
        self.assertEqual(self.branches(), ["feature/login", "main"])

    def test_a_failed_restore_removes_the_worktree_and_the_new_branch_and_names_the_worktree(self):
        warnings = self.failed_restore("feature/login")
        self.assertEqual(len(self.worktrees()), 1)
        self.assertEqual(self.branches(), ["main"])
        self.assertEqual(sorted(os.listdir(self.base)), ["origin.git", "wt-donor"])  # no folder is left
        # The error of `restore` can name a path in the worktree. The user must know that the path is gone.
        path = os.path.join(self.base, worktree.fit_name("feature/login", len("wt-donor")))
        self.assertEqual(warnings, ["warning: the restore did not finish; removed the new worktree %s" % path])

    def test_a_failed_restore_keeps_a_branch_that_existed(self):
        git(self.donor, "branch", "feature/login")
        self.failed_restore("feature/login")
        self.assertEqual(len(self.worktrees()), 1)
        self.assertEqual(self.branches(), ["feature/login", "main"])

    def test_a_stop_with_ctrl_c_cleans_up_too(self):
        with mock.patch.object(swift_restore, "restore", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.new_worktree("feature/login")
        self.assertEqual(len(self.worktrees()), 1)
        self.assertEqual(self.branches(), ["main"])


class GitArguments(WithDonor):
    """A value that starts with `-` must never reach git as an option."""

    def refused_refresh(self, message, **kwargs):
        """Run `refresh`. It must stop with MESSAGE before the build."""
        toolchain = FakeToolchain()
        with self.assertRaisesRegex(worktree.WorktreeError, message):
            worktree.refresh(toolchain, self.donor, log=lambda *_: None, **kwargs)
        self.assertEqual(toolchain.calls, [])

    def test_refresh_refuses_a_remote_that_starts_with_a_dash(self):
        marker = os.path.join(self.base, "marker")
        self.refused_refresh("starts with", remote="--upload-pack=touch " + marker)
        self.assertFalse(os.path.exists(marker))  # git did not run the command

    def test_refresh_refuses_a_branch_that_starts_with_a_dash(self):
        self.refused_refresh("starts with", branch="--all")

    def test_refresh_refuses_a_branch_name_that_git_does_not_allow(self):
        self.refused_refresh("not a valid branch name", branch="a..b")

    def test_new_refuses_a_branch_that_starts_with_a_dash(self):
        with self.assertRaisesRegex(worktree.WorktreeError, "starts with"):
            self.new_worktree("--detach")
        self.assertEqual(len(self.worktrees()), 1)

    def test_new_refuses_a_branch_name_that_git_does_not_allow(self):
        with self.assertRaisesRegex(worktree.WorktreeError, "not a valid branch name"):
            self.new_worktree("a b")
        self.assertEqual(len(self.worktrees()), 1)

    def test_new_refuses_a_base_that_starts_with_a_dash(self):
        with self.assertRaisesRegex(worktree.WorktreeError, "starts with"):
            self.new_worktree("feature/login", base="--orphan")
        self.assertEqual(len(self.worktrees()), 1)

    def test_new_refuses_a_base_that_is_not_a_commit(self):
        with self.assertRaisesRegex(worktree.WorktreeError, "not a commit"):
            self.new_worktree("feature/login", base="no-such-ref")
        self.assertEqual(len(self.worktrees()), 1)

    def test_new_starts_the_branch_at_the_base(self):
        git(self.donor, "commit", "-q", "--allow-empty", "-m", "second")
        path = self.new_worktree("feature/login", base="HEAD~1")
        self.assertEqual(git(path, "rev-parse", "HEAD"), git(self.donor, "rev-parse", "HEAD~1"))


class NewWorktreePreflight(WithDonor):
    """`new` refuses a bad donor before it changes git. `test_donor.py` tests the checks."""

    def test_a_bad_donor_is_refused_before_git_changes_also_with_force(self):
        # The saved flags go away with the folder. The error must name the link, not the flags.
        build = os.path.join(self.donor, ".build")
        shutil.rmtree(build)
        os.symlink(os.path.join(self.base, "nowhere"), build)
        with self.assertRaisesRegex(worktree.WorktreeError, "symlink"):
            self.new_worktree("feature/login", force=True)
        self.assertEqual(len(self.worktrees()), 1)
        self.assertEqual(self.branches(), ["main"])

    def test_without_force_the_problems_of_the_manifest_stop_it_too(self):
        os.remove(manifest_path(self.donor))
        with self.assertRaisesRegex(worktree.WorktreeError, r"debug.yaml does not exist(.|\n)*Use --force"):
            self.new_worktree("feature/login")
        self.assertEqual(len(self.worktrees()), 1)
        self.assertEqual(self.branches(), ["main"])

    def test_with_force_the_warning_comes_once(self):
        os.remove(manifest_path(self.donor))
        lines = []
        self.new_worktree("feature/login", force=True, log=lines.append)
        self.assertEqual(len([line for line in lines if "debug.yaml does not exist" in line]), 1, lines)

    def test_a_link_in_the_branch_is_refused_when_git_has_made_the_folder(self):
        # Only `restore` can see this link. The donor has a real `.build`, but its commit holds a link.
        blob = os.path.join(self.base, "target")
        write(blob, "nowhere", "w")
        link = git(self.donor, "hash-object", "-w", blob)
        git(self.donor, "update-index", "--add", "--cacheinfo", "120000,%s,.build" % link)
        git(self.donor, "commit", "-q", "-m", "a link")
        with self.assertRaisesRegex(RestoreError, r"symlink\. Remove the link"):
            self.new_worktree("feature/login")
        self.assertEqual(len(self.worktrees()), 1)
        self.assertEqual(self.branches(), ["main"])


class CargoProject(WithDonor):
    """The donor is a cargo project with a finished build."""

    def setUp(self):
        super().setUp()
        hide_cargo_settings(self, os.path.join(self.base, "home"))
        cargo_fake.make_project(self.donor)
        put(os.path.join(self.donor, ".gitignore"), "/target\n/.build\n")
        git(self.donor, "add", "-A")
        git(self.donor, "commit", "-q", "-m", "a cargo project")
        cargo_fake.make_build(self.donor)

    def test_the_folder_name_is_the_branch_name(self):
        # The paths can have any length, so `fit_name` is not needed.
        path = self.new_worktree("feature/a-long-branch-name")
        self.assertEqual(path, os.path.join(self.base, "feature-a-long-branch-name"))
        self.assertTrue(os.path.isdir(os.path.join(path, "target", "debug", "build", "dep")))
        self.assertEqual(self.toolchain.calls, [])  # no step of the Swift restore ran

    def test_a_bad_donor_is_refused_before_git_changes(self):
        shutil.rmtree(os.path.join(self.donor, "target"))
        with self.assertRaisesRegex(worktree.WorktreeError, "There is no cargo build"):
            self.new_worktree("feature/login")
        self.assertEqual((len(self.worktrees()), self.branches()), (1, ["main"]))

    def test_a_failed_restore_removes_the_worktree_and_the_new_branch(self):
        with mock.patch.object(cargo_restore, "_clone", side_effect=RestoreError("boom")):
            with self.assertRaisesRegex(RestoreError, "boom"):
                self.new_worktree("feature/login")
        self.assertEqual((len(self.worktrees()), self.branches()), (1, ["main"]))
        self.assertFalse(os.path.exists(os.path.join(self.base, "feature-login")))

    def test_refresh_moves_the_donor_and_runs_the_saved_commands(self):
        git(self.donor, "push", "-q", "origin", "main")
        toolchain = FakeToolchain()
        with mock.patch.object(cargo_build, "build", return_value=5) as build:
            self.assertEqual(worktree.refresh(toolchain, self.donor, log=lambda *_: None), 5)
        self.assertEqual(build.call_args[0], (self.donor,))
        self.assertEqual(toolchain.calls, [])


class NewWorktreePath(unittest.TestCase):
    """`new_worktree` with a real git repository, and without Swift."""

    def make_donor(self, *parts):
        donor = os.path.join(os.path.realpath(tempfile.mkdtemp()), *parts)
        os.makedirs(donor)
        subprocess.run(["git", "init", "-q", "-b", "main", donor], check=True)
        user = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(["git", "-C", donor] + user + ["commit", "-q", "--allow-empty", "-m", "first"], check=True)
        swift_build.build(FakeToolchain(), donor)
        return donor

    def new_worktree(self, donor, branch, parent=None):
        return worktree.new_worktree(FakeToolchain(), donor, branch, parent=parent, log=lambda *_: None)

    def worktrees(self, donor):
        r = subprocess.run(["git", "-C", donor, "worktree", "list"], capture_output=True, text=True, check=True)
        return r.stdout.splitlines()

    def test_non_ascii_characters_in_the_common_part_of_the_path_are_fine(self):
        donor = self.make_donor("jörg", "wt-donor")
        path = self.new_worktree(donor, "feature/login")
        self.assertEqual(len(os.fsencode(path)), len(os.fsencode(donor)))
        self.assertEqual(len(self.worktrees(donor)), 2)
        self.assertEqual(doctor.doctor(path), [("M", "match")])

    def test_non_ascii_characters_in_the_donor_name_are_refused_before_the_worktree_exists(self):
        # The new name is ASCII and has as many bytes as the donor name. A module file stores
        # the 2 bytes of "é" in 156 bits, but 2 ASCII bytes in 24 bits.
        donor = self.make_donor("wt-donor-é")
        with self.assertRaisesRegex(worktree.WorktreeError, "bit"):
            self.new_worktree(donor, "feature/login")
        self.assertEqual(len(self.worktrees(donor)), 1)

    def test_a_parent_with_other_characters_is_measured_in_bytes(self):
        # "jörg" and "jorg" have 4 characters, but 5 and 4 bytes. The name must be 1 byte longer.
        donor = self.make_donor("jörg", "wt-donor")
        parent = os.path.join(os.path.dirname(os.path.dirname(donor)), "jorg")
        os.makedirs(parent)
        with self.assertRaisesRegex(worktree.WorktreeError, "bit"):
            self.new_worktree(donor, "feature/login", parent=parent)
        self.assertEqual(len(self.worktrees(donor)), 1)


if __name__ == "__main__":
    unittest.main()
