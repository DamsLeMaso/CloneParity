import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, tracked_changes


class StatusFramingTest(unittest.TestCase):
    def test_valid(self):
        for raw, expected in [("", []), (" M a\0D  b\0", ["a", "b"])]:
            with patch("cloneparity.gitutil.git", return_value=raw):
                self.assertEqual(tracked_changes(Path(".")), expected)

    def test_malformed(self):
        for raw in [" M a", " M \0", " M a\0\0", "badpath\0"]:
            with self.subTest(raw=raw):
                with patch("cloneparity.gitutil.git", return_value=raw):
                    with self.assertRaises(GitError):
                        tracked_changes(Path("."))
