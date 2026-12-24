"""Reject nonintegral repeat counts before capturing a repository."""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cloneparity.engine import UsageError
from cloneparity.proof import _prove


class ProofRepeatTypeTests(unittest.TestCase):
    def test_invalid_repeat_does_not_capture(self):
        for repeat in (True, False, 1.5, 2.0, "2", None, float("nan"), 0, 4):
            with self.subTest(repeat=repeat):
                args = SimpleNamespace(repo=".", max_mib=1, repeat=repeat)
                with patch("cloneparity.proof.repo_root", return_value=Path(".")), patch("cloneparity.proof._capture") as capture:
                    with self.assertRaisesRegex(UsageError, "--repeat"):
                        _prove(args, [], None)
                    capture.assert_not_called()
