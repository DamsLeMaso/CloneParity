"""Regression tests for strict Git name-status framing."""
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, changed_paths


class ChangedPathsTests(unittest.TestCase):
    def test_valid_records(self):
        for output, expected in (
            ("", []),
            ("M\0a file\0D\0other\0", [("M", "a file"), ("D", "other")]),
        ):
            with self.subTest(output=output), patch("cloneparity.gitutil.git", return_value=output):
                self.assertEqual(changed_paths(Path(".")), expected)

    def test_malformed_records(self):
        for output in ("M\0", "M\0file", "M\0\0", "M\0file\0D\0", "\0"):
            with self.subTest(output=output), patch("cloneparity.gitutil.git", return_value=output):
                with self.assertRaisesRegex(GitError, "malformed Git name-status"):
                    changed_paths(Path("."))
