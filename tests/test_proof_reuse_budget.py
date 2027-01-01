import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.proof import _reuse_fingerprint


class ReuseBudgetTests(unittest.TestCase):
    def test_invalid_budget_refuses_before_filesystem_scan(self):
        for budget in (float("nan"), float("inf"), -float("inf"), -1):
            with self.subTest(budget=budget), patch("pathlib.Path.lstat") as scan:
                reasons = []
                self.assertIsNone(_reuse_fingerprint(Path("unused"), reasons, budget))
                self.assertEqual(reasons, ["invalid reuse time budget"])
                scan.assert_not_called()

    def test_zero_budget_is_exhausted_without_scanning(self):
        with patch("pathlib.Path.lstat") as scan:
            reasons = []
            self.assertIsNone(_reuse_fingerprint(Path("unused"), reasons, 0))
            self.assertEqual(reasons, ["reuse time budget exceeded"])
            scan.assert_not_called()
