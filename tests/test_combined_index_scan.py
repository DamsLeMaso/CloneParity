import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import git
from cloneparity.proof import _checked_index
from cloneparity.engine import UsageError


class CombinedIndexScanTests(unittest.TestCase):
    def test_combined_scan_preserves_index_and_untracked_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git(["init", "-q"], root)
            (root / "tracked").write_text("tracked")
            (root / ".gitignore").write_text("ignored\n")
            git(["add", "."], root)
            (root / "space name").write_text("new")
            (root / "ignored").write_text("ignored")
            expected = _checked_index(root)
            with patch("cloneparity.proof.git", wraps=git) as call:
                staged, untracked = _checked_index(root, include_untracked=True)
                self.assertEqual(call.call_count, 1)
            self.assertEqual(staged, expected)
            self.assertEqual(untracked, {"space name"})
            git(["update-index", "--assume-unchanged", "tracked"], root)
            with self.assertRaises(UsageError):
                _checked_index(root, include_untracked=True)
