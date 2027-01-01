"""Quarantine paths from receive hooks must not leak into experiments."""
import unittest
from unittest.mock import patch
from cloneparity.gitutil import without_git_locals, _env


class QuarantineEnvironmentTests(unittest.TestCase):
    def test_quarantine_removed_in_both_modes(self):
        for keep in (False, True):
            with self.subTest(keep=keep):
                self.assertEqual(without_git_locals({"GIT_QUARANTINE_PATH": "/source/quarantine", "PATH": "fixture"}, keep_config=keep), {"PATH": "fixture"})

    def test_git_wrapper_does_not_inherit_quarantine(self):
        with patch.dict("os.environ", {"GIT_QUARANTINE_PATH": "/source/quarantine"}):
            self.assertNotIn("GIT_QUARANTINE_PATH", _env())
