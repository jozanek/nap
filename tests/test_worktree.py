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

    def test_the_error_for_a_long_parent_says_how_much_shorter_it_must_be(self):
        # With a parent that is longer than the folder of the donor, the room for the name is below 0.
        with self.assertRaisesRegex(worktree.WorktreeError, r"room for only 0\. .*--parent that is 11 characters shorter"):
            worktree.fit_name("fix", -3)

    def test_a_donor_name_that_is_too_short_is_refused(self):
        with self.assertRaises(worktree.WorktreeError):
            worktree.fit_name("fix", 5)


class NewWorktreePath(unittest.TestCase):
    """`new_worktree` with a real git repository, and without Swift."""

    def make_donor(self, *parts):
        donor = os.path.join(os.path.realpath(tempfile.mkdtemp()), *parts)
        os.makedirs(donor)
        subprocess.run(["git", "init", "-q", "-b", "main", donor], check=True)
        user = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(["git", "-C", donor] + user + ["commit", "-q", "--allow-empty", "-m", "first"], check=True)
        flags.save(donor, True, [])
        return donor

    def new_worktree(self, donor, branch, parent=None):
        with mock.patch.object(swift, "supports_hashing", return_value=False), mock.patch.object(
            restore, "restore"
        ) as fake_restore:
            path = worktree.new_worktree(donor, branch, parent=parent, force=True, log=lambda *_: None)
        fake_restore.assert_called_once()
        return path

    def worktrees(self, donor):
        r = subprocess.run(["git", "-C", donor, "worktree", "list"], capture_output=True, text=True, check=True)
        return r.stdout.splitlines()

    def test_non_ascii_characters_in_the_common_part_of_the_path_are_fine(self):
        donor = self.make_donor("jörg", "wt-donor")
        path = self.new_worktree(donor, "feature/login")
        self.assertEqual(len(os.fsencode(path)), len(os.fsencode(donor)))
        self.assertEqual(len(self.worktrees(donor)), 2)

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
