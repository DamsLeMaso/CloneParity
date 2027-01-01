"""Regression tests for mandatory Git state inspections."""
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, git_state

NAMES = ("HEAD", "shallow", "hooks", "info")
COMBINED = ["rev-parse", *(a for n in NAMES for a in ("--git-path", n))]


class GitStateInspectionTests(unittest.TestCase):
    def test_required_inspections_fail_closed(self):
        required = (
            COMBINED,
            ["for-each-ref", "--format=%(HEAD) %(refname) %(objectname)"],
            ["config", "--list", "-z"], ["ls-files", "-v", "-z"])
        for failing in required:
            with self.subTest(command=failing):
                def fake_git(args, cwd, check=True):
                    if args == failing and check:
                        raise GitError("inspection failed")
                    if args == COMBINED:
                        return "".join(f".git/{name}\n" for name in NAMES)
                    return ""
                with patch("cloneparity.gitutil.git", side_effect=fake_git):
                    with self.assertRaises(GitError):
                        git_state(Path("."))

    def test_ambiguous_paths_fall_back_and_fail_closed(self):
        for name in NAMES:
            failing = ["rev-parse", "--git-path", name]
            with self.subTest(command=failing):
                def fake_git(args, cwd, check=True):
                    if args == failing and check:
                        raise GitError("inspection failed")
                    if args == COMBINED:
                        # More newlines than answers: one path contains a newline.
                        return "".join(f".git/{n}\n" for n in NAMES) + "extra\n"
                    if args in (["rev-parse", "--git-path", n] for n in NAMES):
                        return f".git/{args[-1]}\n"
                    return ""
                with patch("cloneparity.gitutil.git", side_effect=fake_git):
                    with self.assertRaises(GitError):
                        git_state(Path("."))
