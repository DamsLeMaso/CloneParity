"""Regression tests for mandatory Git state inspections."""
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, git_state


class GitStateInspectionTests(unittest.TestCase):
    def test_required_inspections_fail_closed(self):
        required = (
            ["rev-parse", "--git-path", "HEAD", "--git-path", "shallow",
             "--git-path", "hooks", "--git-path", "info"],
            ["for-each-ref", "--format=%(HEAD) %(refname) %(objectname)"],
            ["config", "--list", "-z"], ["ls-files", "-v", "-z"])
        for failing in required:
            with self.subTest(command=failing):
                def fake_git(args, cwd, check=True):
                    if args == failing and check:
                        raise GitError("inspection failed")
                    return ""
                with patch("cloneparity.gitutil.git", side_effect=fake_git):
                    with self.assertRaises(GitError):
                        git_state(Path("."))
