import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, ignored_among


class IgnoredAmongTests(unittest.TestCase):
    @patch("cloneparity.gitutil.subprocess.run")
    def test_exit_codes(self, run):
        for code, output, expected in [(0, "cache/\0", {"cache/"}), (1, "", set())]:
            with self.subTest(code=code):
                run.return_value = subprocess.CompletedProcess([], code, output, "")
                self.assertEqual(ignored_among(Path("."), ["cache/"]), expected)
        for code in (2, 128, -9):
            with self.subTest(code=code):
                run.return_value = subprocess.CompletedProcess([], code, "", "error")
                with self.assertRaises(GitError):
                    ignored_among(Path("."), ["cache/"])

    @patch("cloneparity.gitutil.subprocess.run")
    def test_empty_input_skips_git(self, run):
        self.assertEqual(ignored_among(Path("."), []), set())
        run.assert_not_called()
