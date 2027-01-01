import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity import proof
from cloneparity.engine import UsageError


class CaptureInspectionTests(unittest.TestCase):
    def test_unreadable_changed_path_is_not_a_deletion(self):
        with patch.object(proof, "head_commit", return_value="a" * 40), \
             patch.object(proof, "gitlinks", return_value=set()), \
             patch.object(proof, "uses_lfs", return_value=False), \
             patch.object(proof, "_checked_index", return_value=("", set())), \
             patch.object(proof, "changed_paths", return_value=[("M", "file.txt")]), \
             patch.object(proof, "git", return_value=""), \
             patch.object(proof, "_path") as path:
            path.return_value.lstat.side_effect = PermissionError("denied")
            with self.assertRaisesRegex(UsageError, "cannot inspect snapshot file: file.txt"):
                proof._capture(Path("."), 1024)
