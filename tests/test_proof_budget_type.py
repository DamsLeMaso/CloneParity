"""Proof rejects non-integral byte budgets before capture."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from cloneparity import proof
from cloneparity.engine import UsageError


class ProofBudgetTests(unittest.TestCase):
    def test_non_integer_budget_is_rejected(self):
        for value in (True, 1.5, float("nan"), "2"):
            with self.subTest(value=value), patch.object(proof, "repo_root"), patch.object(proof, "_capture") as capture:
                with self.assertRaises(UsageError):
                    proof._prove(SimpleNamespace(repo=".", max_mib=value), [], [])
                capture.assert_not_called()
