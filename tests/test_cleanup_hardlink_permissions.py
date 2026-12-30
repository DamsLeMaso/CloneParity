"""Cleanup must not chmod an inode shared with an external file."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import _writable_handler


class CleanupHardlinkTests(unittest.TestCase):
    def test_handler_does_not_chmod_shared_inode(self):
        with tempfile.TemporaryDirectory() as temp:
            outside = Path(temp) / "outside"
            outside.write_text("keep")
            root = Path(temp) / "checkout"
            root.mkdir()
            linked = root / "linked"
            try:
                os.link(outside, linked)
            except OSError as exc:
                self.skipTest(f"hardlinks unavailable: {exc}")
            with patch("cloneparity.gitutil.os.chmod", wraps=os.chmod) as chmod:
                _writable_handler(root)(os.unlink, linked, PermissionError())
                self.assertNotIn(linked, [call.args[0] for call in chmod.call_args_list])
            self.assertFalse(linked.exists())
            self.assertEqual(outside.read_text(), "keep")

    def test_handler_still_chmods_independent_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            file = root / "ordinary"
            file.write_text("remove")
            with patch("cloneparity.gitutil.os.chmod", wraps=os.chmod) as chmod:
                _writable_handler(root)(os.unlink, file, PermissionError())
                self.assertIn(file, [call.args[0] for call in chmod.call_args_list])
            self.assertFalse(file.exists())
