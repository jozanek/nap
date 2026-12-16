import os
import subprocess
import tempfile
import unittest
from unittest import mock

from nap import flags, restore, swift, worktree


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

    def test_a_donor_name_that_is_too_short_is_refused(self):
        with self.assertRaises(worktree.WorktreeError):
            worktree.fit_name("fix", 5)


def git(folder, *args):
    user = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    r = subprocess.run(["git", "-C", folder] + user + list(args), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


class WithDonor(unittest.TestCase):
    """A donor on `main`, with a bare `origin`. No Swift is needed."""

    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp())
        self.origin = os.path.join(self.base, "origin.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.origin], check=True)
        self.donor = os.path.join(self.base, "wt-donor")
        subprocess.run(["git", "init", "-q", "-b", "main", self.donor], check=True)
        git(self.donor, "commit", "-q", "--allow-empty", "-m", "first")
        git(self.donor, "remote", "add", "origin", self.origin)
        git(self.donor, "push", "-q", "origin", "main")
        flags.save(self.donor, True, [])

    def worktrees(self):
        return git(self.donor, "worktree", "list").splitlines()

    def branches(self):
        return git(self.donor, "branch", "--list", "--format=%(refname:short)").splitlines()

    def new_worktree(self, branch, **kwargs):
        with mock.patch.object(swift, "supports_hashing", return_value=False):
            return worktree.new_worktree(self.donor, branch, force=True, log=lambda *_: None, **kwargs)


class NewWorktreeFailure(WithDonor):
    def test_a_failed_restore_removes_the_worktree_and_the_new_branch(self):
        with mock.patch.object(restore, "restore", side_effect=restore.RestoreError("boom")):
            with self.assertRaisesRegex(restore.RestoreError, "boom"):
                self.new_worktree("feature/login")
        self.assertEqual(len(self.worktrees()), 1)
        self.assertEqual(self.branches(), ["main"])
        self.assertEqual(sorted(os.listdir(self.base)), ["origin.git", "wt-donor"])  # no folder is left

    def test_a_failed_restore_keeps_a_branch_that_existed(self):
        git(self.donor, "branch", "feature/login")
        with mock.patch.object(restore, "restore", side_effect=restore.RestoreError("boom")):
            with self.assertRaises(restore.RestoreError):
                self.new_worktree("feature/login")
        self.assertEqual(len(self.worktrees()), 1)
        self.assertEqual(self.branches(), ["feature/login", "main"])

    def test_a_stop_with_ctrl_c_cleans_up_too(self):
        with mock.patch.object(restore, "restore", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.new_worktree("feature/login")
        self.assertEqual(len(self.worktrees()), 1)
        self.assertEqual(self.branches(), ["main"])

    def test_a_worktree_that_worked_stays(self):
        with mock.patch.object(restore, "restore"):
            path = self.new_worktree("feature/login")
        self.assertTrue(os.path.isdir(path))
        self.assertEqual(len(self.worktrees()), 2)


class GitArguments(WithDonor):
    """A value that starts with `-` must never reach git as an option."""

    def test_refresh_refuses_a_remote_that_starts_with_a_dash(self):
        marker = os.path.join(self.base, "marker")
        with self.assertRaisesRegex(worktree.WorktreeError, "starts with"):
            worktree.refresh(self.donor, remote="--upload-pack=touch " + marker, build=False, log=lambda *_: None)
        self.assertFalse(os.path.exists(marker))  # git did not run the command

    def test_refresh_refuses_a_branch_that_starts_with_a_dash(self):
        with self.assertRaisesRegex(worktree.WorktreeError, "starts with"):
            worktree.refresh(self.donor, branch="--all", build=False, log=lambda *_: None)

    def test_refresh_refuses_a_branch_name_that_git_does_not_allow(self):
        with self.assertRaisesRegex(worktree.WorktreeError, "not a valid branch name"):
            worktree.refresh(self.donor, branch="a..b", build=False, log=lambda *_: None)

    def test_refresh_works_with_a_good_remote_and_branch(self):
        git(self.donor, "commit", "-q", "--allow-empty", "-m", "second")
        git(self.donor, "push", "-q", "origin", "main")
        self.assertEqual(worktree.refresh(self.donor, build=False, log=lambda *_: None), 0)
        self.assertEqual(git(self.donor, "rev-parse", "HEAD"), git(self.origin, "rev-parse", "main"))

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
        with mock.patch.object(restore, "restore"):
            path = self.new_worktree("feature/login", base="HEAD~1")
        self.assertEqual(git(path, "rev-parse", "HEAD"), git(self.donor, "rev-parse", "HEAD~1"))


if __name__ == "__main__":
    unittest.main()
