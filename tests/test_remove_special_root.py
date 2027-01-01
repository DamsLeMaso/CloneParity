import os
import tempfile
import unittest
from pathlib import Path

from cloneparity.gitutil import remove_tree


class RemoveSpecialRootTests(unittest.TestCase):
    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires FIFO support")
    def test_fifo_root_is_unlinked(self):
        with tempfile.TemporaryDirectory() as tmp:
            fifo = Path(tmp) / "pipe"
            os.mkfifo(fifo)
            self.assertTrue(remove_tree(fifo, attempts=1))
            self.assertFalse(os.path.lexists(fifo))
