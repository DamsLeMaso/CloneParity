"""Regression tests for checkout reset failures."""
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import reset_checkout, GitError


class ResetCheckoutErrors(unittest.TestCase):
    def test_os_error_at_each_reset_stage(self):
        for stage in range(3):
            with self.subTest(stage=stage):
                with patch("cloneparity.gitutil.git", side_effect=[""] * stage + [OSError("unavailable")]) as run:
                    self.assertFalse(reset_checkout(Path("."), "HEAD"))
                    self.assertEqual(run.call_count, stage + 1)

    def test_git_error_and_success(self):
        with patch("cloneparity.gitutil.git", side_effect=GitError("failed")):
            self.assertFalse(reset_checkout(Path("."), "HEAD"))
        with patch("cloneparity.gitutil.git", return_value=""):
            self.assertTrue(reset_checkout(Path("."), "HEAD"))
