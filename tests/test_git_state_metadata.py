"""Unreadable Git metadata must not look absent."""
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import git_state


class GitStateMetadataTests(unittest.TestCase):
    def test_unreadable_shallow_boundary(self):
        with patch("cloneparity.gitutil.git", return_value="shallow"), \
                patch.object(Path, "read_bytes", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                git_state(Path("."))

    def test_unreadable_metadata_directory(self):
        with patch("cloneparity.gitutil.git", return_value="metadata"), \
                patch.object(Path, "read_bytes", side_effect=FileNotFoundError), \
                patch("cloneparity.gitutil.os.scandir", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                git_state(Path("."))

    def test_missing_metadata_is_allowed(self):
        with patch("cloneparity.gitutil.git", return_value="metadata"), \
                patch.object(Path, "read_bytes", side_effect=FileNotFoundError), \
                patch("cloneparity.gitutil.os.scandir", side_effect=FileNotFoundError):
            self.assertEqual(len(git_state(Path("."))), 64)
