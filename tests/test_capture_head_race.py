import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity import proof
from cloneparity.engine import UsageError


class CaptureHeadRaceTests(unittest.TestCase):
    def test_head_moves_during_final_index_scan(self):
        with patch.object(proof, "head_commit", side_effect=["a", "a", "b"]), \
             patch.object(proof, "gitlinks", return_value=set()), \
             patch.object(proof, "uses_lfs", return_value=False), \
             patch.object(proof, "_checked_index", side_effect=[("", set()), ""]), \
             patch.object(proof, "changed_paths", return_value=[]), \
             patch.object(proof, "git", return_value=""):
            with self.assertRaisesRegex(UsageError, "HEAD or index changed"):
                proof._capture(Path("."), 1024)
