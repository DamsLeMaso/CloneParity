import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, changed_paths


class ChangedPathsOutputTests(unittest.TestCase):
    def test_malformed_output_is_rejected(self):
        for output in ("M\0", "M\0file", "M\0\0", "M\0file\0D\0"):
            with self.subTest(output=output), patch("cloneparity.gitutil.git", return_value=output):
                with self.assertRaises(GitError):
                    changed_paths(Path("."))

    def test_valid_output(self):
        for output, expected in (("", []), ("M\0a\0D\0b\0", [("M", "a"), ("D", "b")])):
            with self.subTest(output=output), patch("cloneparity.gitutil.git", return_value=output):
                self.assertEqual(changed_paths(Path(".")), expected)
