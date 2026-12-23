import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, changed_paths


class ChangedPathsFramingTests(unittest.TestCase):
    def test_valid(self):
        for raw, expected in [("", []), ("M\0a\0D\0b\0", [("M", "a"), ("D", "b")])]:
            with self.subTest(raw=raw), patch("cloneparity.gitutil.git", return_value=raw):
                self.assertEqual(changed_paths(Path(".")), expected)

    def test_malformed(self):
        for raw in ("M\0", "M\0a", "M\0\0", "\0a\0"):
            with self.subTest(raw=raw), patch("cloneparity.gitutil.git", return_value=raw):
                with self.assertRaises(GitError):
                    changed_paths(Path("."))
