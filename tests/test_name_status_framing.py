import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, changed_paths


class NameStatusFramingTest(unittest.TestCase):
    def test_valid_records(self):
        for output, expected in [("", []), ("M\0a\0D\0b\0", [("M", "a"), ("D", "b")])]:
            with patch("cloneparity.gitutil.git", return_value=output):
                self.assertEqual(changed_paths(Path(".")), expected)

    def test_malformed_records_fail_closed(self):
        for output in ("M\0", "M\0a", "M\0\0", "M\0a\0D\0"):
            with self.subTest(output=output), patch("cloneparity.gitutil.git", return_value=output):
                with self.assertRaisesRegex(GitError, "malformed"):
                    changed_paths(Path("."))
