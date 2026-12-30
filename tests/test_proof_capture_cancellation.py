"""Cancellation during initial capture must stop before checkout planning."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from cloneparity import proof


class ProofCaptureCancellationTests(unittest.TestCase):
    def test_cancel_during_capture_stops_before_environment_or_seed(self):
        cancel = threading.Event()
        args = SimpleNamespace(repo="fixture", max_mib=1, repeat=1, expect_snapshot=None)

        def capture(*unused):
            cancel.set()
            return proof.Snapshot("a" * 40, (), "b" * 64)

        with patch.object(proof, "repo_root", return_value="fixture"), \
                patch.object(proof, "_capture", side_effect=capture) as captured, \
                patch.object(proof, "without_git_locals") as environment, \
                patch.object(proof.tempfile, "mkdtemp") as temporary:
            with self.assertRaises(KeyboardInterrupt):
                proof.prove(args, [], None, cancel)
            captured.assert_called_once()
            environment.assert_not_called()
            temporary.assert_not_called()
