"""Ignore inspection must distinguish no matches from Git failures."""
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, ignored_among


class IgnoreInspectionTests(unittest.TestCase):
    def test_no_matches(self):
        with patch("cloneparity.gitutil.subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "")):
            self.assertEqual(ignored_among(Path("."), ["a"]), set())

    def test_matches(self):
        with patch("cloneparity.gitutil.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "a\0", "")):
            self.assertEqual(ignored_among(Path("."), ["a"]), {"a"})

    def test_failure(self):
        with patch("cloneparity.gitutil.subprocess.run", return_value=subprocess.CompletedProcess([], 128, "", "fatal: inspection failed")):
            with self.assertRaises(GitError):
                ignored_among(Path("."), ["a"])
