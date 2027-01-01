"""Empty Git version output must be reported as unknown."""
import unittest
from unittest.mock import patch

from cloneparity.gitutil import git_version


class GitVersionTests(unittest.TestCase):
    def test_empty_git_version_is_unknown(self):
        with patch("cloneparity.gitutil.git", return_value=" \n"):
            self.assertEqual(git_version(), "unknown")

    def test_nonempty_git_version_is_preserved(self):
        with patch("cloneparity.gitutil.git", return_value="git version 2.45.0\n"):
            self.assertEqual(git_version(), "git version 2.45.0")
