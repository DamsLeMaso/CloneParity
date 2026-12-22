"""A private proof seed must not silently retain its source remote."""
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError
from cloneparity.proof import _private_seed


class PrivateSeedRemoteTests(unittest.TestCase):
    def test_remote_removal_failure_aborts_seed(self):
        root = Path("source")
        work = Path("work")
        commit = "a" * 40

        def fake_git(args, cwd, check=True):
            if args[:2] == ["rev-parse", "--verify"]:
                return commit
            if args == ["remote", "remove", "origin"] and check:
                raise GitError("remote removal failed")
            return ""

        with patch("cloneparity.proof.git", side_effect=fake_git):
            with self.assertRaisesRegex(GitError, "remote removal failed"):
                _private_seed(root, work, commit)
