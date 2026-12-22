import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, repo_root


class RepoRootTests(unittest.TestCase):
    def test_invalid_root_is_not_current_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            for output in ("", "\n", "relative/path\n"):
                with self.subTest(output=output), patch("cloneparity.gitutil.git", return_value=output):
                    with self.assertRaises(GitError):
                        repo_root(directory)

    def test_absolute_root_preserves_trailing_space(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo "
            with patch("cloneparity.gitutil.git", return_value=str(root) + "\n"):
                self.assertEqual(repo_root(directory), root.resolve())
