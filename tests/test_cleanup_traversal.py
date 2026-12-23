"""Cleanup traversal failures must not escape the boolean contract."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import remove_tree


class CleanupTraversalTests(unittest.TestCase):
    def test_traversal_failure_returns_false(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "checkout"
            target.mkdir()
            for error in (OSError("locked"), RecursionError("deep tree")):
                with self.subTest(error=type(error).__name__), patch(
                    "cloneparity.gitutil.shutil.rmtree", side_effect=error
                ), patch("cloneparity.gitutil.time.sleep"):
                    self.assertFalse(remove_tree(target, attempts=2))
                    self.assertTrue(target.exists())

