import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, untracked_paths


class UntrackedFramingTests(unittest.TestCase):
    def test_malformed_output(self):
        for ignored in (False, True):
            for output in ("file", "a\0b", "a\0\0", "\0"):
                with self.subTest(ignored=ignored, output=output):
                    with patch("cloneparity.gitutil.git", return_value=output):
                        with self.assertRaisesRegex(GitError, "malformed untracked"):
                            untracked_paths(Path("."), ignored)

    def test_valid_output(self):
        for output, expected in (("", []), ("z/\0a b\0", ["a b", "z/"])):
            with patch("cloneparity.gitutil.git", return_value=output):
                self.assertEqual(untracked_paths(Path("."), False), expected)
