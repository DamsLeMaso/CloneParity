"""Reject oversized snapshots before sorting changed paths."""
import unittest
from unittest.mock import patch

from cloneparity import proof
from cloneparity.engine import UsageError


class CapturePathLimitTests(unittest.TestCase):
    def test_oversized_union_is_not_sorted(self):
        with patch.object(proof, "head_commit", return_value="head"), \
             patch.object(proof, "gitlinks", return_value=set()), \
             patch.object(proof, "uses_lfs", return_value=False), \
             patch.object(proof, "_checked_index", return_value=("", {"b"})), \
             patch.object(proof, "changed_paths", return_value=[("M", "a")]), \
             patch.object(proof, "git", return_value=""), \
             patch.object(proof, "MAX_FILES", 1), \
             patch.object(proof, "sorted", create=True) as sort:
            with self.assertRaisesRegex(UsageError, "changed-path limit"):
                proof._capture(None, 1024)
            sort.assert_not_called()
