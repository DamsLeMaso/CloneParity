import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, is_linked_worktree


class LinkedWorktreeInspectionTests(unittest.TestCase):
    def test_errors_are_not_negative_results(self):
        for results in ([GitError("inspection failed")],
                        ["/repo/.git", GitError("inspection failed")],
                        ["", "/repo/.git"], ["/repo/.git", ""]):
            with self.subTest(results=results), patch(
                    "cloneparity.gitutil.git", side_effect=results) as git:
                with self.assertRaises(GitError):
                    is_linked_worktree(Path("."))
                self.assertTrue(all(call.kwargs.get("check", True)
                                    for call in git.call_args_list))

    def test_regular_and_linked_worktrees(self):
        root = Path.cwd()
        common = str(root / ".git")
        for directory, expected in ((common, False),
                                    (str(root / ".git" / "worktrees" / "other"), True)):
            with self.subTest(directory=directory), patch(
                    "cloneparity.gitutil.git", side_effect=[directory, common]):
                self.assertEqual(is_linked_worktree(root), expected)
