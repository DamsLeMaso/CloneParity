import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch
from cloneparity.gitutil import GitError, ignored_among


class IgnoreInspectionTests(unittest.TestCase):
    def test_error_is_not_no_matches(self):
        with patch("cloneparity.gitutil.subprocess.run", return_value=CompletedProcess([], 128, b"", b"fatal")):
            with self.assertRaisesRegex(GitError, "exit 128"):
                ignored_among(Path("."), ["a"])

    def test_no_matches_and_matches(self):
        for code, output, expected in [(1, b"", set()), (0, b"a\x00", {"a"})]:
            with self.subTest(code=code), patch("cloneparity.gitutil.subprocess.run", return_value=CompletedProcess([], code, output, b"")):
                self.assertEqual(ignored_among(Path("."), ["a"]), expected)
