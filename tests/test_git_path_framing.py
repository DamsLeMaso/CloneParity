"""Regression tests for byte-preserving Git path output."""
import os
import tempfile
import unittest
from pathlib import Path

from cloneparity.gitutil import git, changed_paths


@unittest.skipIf(os.name == "nt", "Windows forbids CR in filenames")
class GitPathFramingTests(unittest.TestCase):
    def test_literal_cr_and_crlf_paths_remain_distinct(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            git(["init", "-q"], root)
            names = ["a\rb", "a\nb", "a\r\nb"]
            for name in names:
                (root / name).write_bytes(b"before")
            git(["add", "--all"], root)
            git(["-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "fixture"], root)
            for name in names:
                (root / name).write_bytes(b"after")
            self.assertEqual({path for _, path in changed_paths(root)}, set(names))
            self.assertEqual(set(git(["ls-files", "-z"], root).split("\0")) - {""},
                             set(names))
