"""Regression tests for unreadable Git metadata."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, git, git_state


class GitMetadataReadTests(unittest.TestCase):
    def test_unreadable_metadata_is_not_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git(["init", "--quiet"], root)
            git(["-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "--allow-empty", "-m", "initial"], root)
            self.assertEqual(git_state(root), git_state(root))
            with patch("pathlib.Path.read_bytes", side_effect=PermissionError("denied")):
                with self.assertRaisesRegex(GitError, "shallow boundary"):
                    git_state(root)
            with patch("cloneparity.gitutil.os.scandir", side_effect=PermissionError("denied")):
                with self.assertRaisesRegex(GitError, "hooks directory"):
                    git_state(root)
