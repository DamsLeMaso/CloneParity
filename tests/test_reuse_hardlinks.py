"""Hardlinked files must prevent in-place checkout reuse."""
import os
import tempfile
import unittest
from pathlib import Path

from cloneparity.gitutil import reusable_tree


class ReuseHardlinkTests(unittest.TestCase):
    def test_external_hardlink_rejects_reuse(self):
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder)
            root = parent / "checkout"
            root.mkdir()
            original = parent / "original"
            original.write_bytes(b"fixture")
            target = root / "file"
            target.write_bytes(b"fixture")
            self.assertTrue(reusable_tree(root))
            target.unlink()
            try:
                os.link(original, target)
            except OSError as exc:
                self.skipTest("hardlinks unavailable: " + str(exc))
            self.assertFalse(reusable_tree(root))
            target.unlink()
            self.assertTrue(reusable_tree(root))
