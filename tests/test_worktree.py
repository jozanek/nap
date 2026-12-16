import unittest

from nap import worktree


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

    def test_the_error_for_a_long_parent_shows_no_negative_length(self):
        # With a parent that is longer than the folder of the donor, the room for the name is below 0.
        with self.assertRaisesRegex(worktree.WorktreeError, r"can have only 0 characters.*shorter --parent"):
            worktree.fit_name("fix", -3)

    def test_a_donor_name_that_is_too_short_is_refused(self):
        with self.assertRaises(worktree.WorktreeError):
            worktree.fit_name("fix", 5)


if __name__ == "__main__":
    unittest.main()
