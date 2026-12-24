import unittest
from types import SimpleNamespace
from unittest.mock import patch
from cloneparity.proof import _prove, UsageError

class MaxMibValidationTests(unittest.TestCase):
    def test_invalid_budget_rejected_before_capture(self):
        for value in (True, 1.5, "2", None, float("nan"), 0, 8193):
            with self.subTest(value=value), patch("cloneparity.proof.repo_root"), patch("cloneparity.proof._capture") as capture:
                with self.assertRaises(UsageError):
                    _prove(SimpleNamespace(repo=".", max_mib=value, repeat=1), [], None)
                capture.assert_not_called()
