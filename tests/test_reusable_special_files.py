"""Checkout reuse must reject special filesystem entries."""
import os
import tempfile
import unittest
from pathlib import Path

from cloneparity.gitutil import reusable_tree


class ReusableSpecialFileTests(unittest.TestCase):
    def test_regular_tree_is_reusable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "regular.txt").write_text("ok", encoding="utf-8")
            self.assertTrue(reusable_tree(root))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO unavailable")
    def test_nested_fifo_prevents_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested = root / "nested"
            nested.mkdir()
            os.mkfifo(nested / "pipe", 0o600)
            self.assertFalse(reusable_tree(root))
