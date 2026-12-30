import unittest
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
from cloneparity.engine import UsageError
from cloneparity.proof import _prove


class ExpectedSnapshotValidationTests(unittest.TestCase):
    def test_invalid_expected_digest_does_not_scan_repository(self):
        args = SimpleNamespace(repo=".", max_mib=1, repeat=1, expect_snapshot="invalid")
        with patch("cloneparity.proof.repo_root", return_value=Path(".")), patch("cloneparity.proof._capture") as capture:
            with self.assertRaisesRegex(UsageError, "64-digit SHA-256"):
                _prove(args, [], None)
            capture.assert_not_called()
