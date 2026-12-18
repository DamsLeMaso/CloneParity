import unittest
from pathlib import Path
from unittest.mock import patch
from cloneparity.gitutil import GitError, tracked_changes

class TrackedChangesTest(unittest.TestCase):
    def test_status_failure_propagates(self):
        with patch("cloneparity.gitutil.git", side_effect=GitError("status failed")):
            with self.assertRaises(GitError):
                tracked_changes(Path("."))

    def test_status_disables_rename_detection(self):
        with patch("cloneparity.gitutil.git", return_value="D  old\0A  new\0") as git:
            self.assertEqual(tracked_changes(Path(".")), ["old", "new"])
            git.assert_called_once_with(["status", "--porcelain=v1", "-z", "--untracked-files=no", "--no-renames"], Path("."))
