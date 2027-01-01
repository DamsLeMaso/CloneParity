import os
import tempfile
import unittest
from pathlib import Path

from cloneparity.gitutil import reusable_tree


class ReuseSpecialFileTests(unittest.TestCase):
    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires POSIX FIFO")
    def test_fifo_blocks_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "regular").write_text("ok")
            self.assertTrue(reusable_tree(root))
            os.mkfifo(root / "pipe")
            self.assertFalse(reusable_tree(root))
