"""Regression tests for the root of a reusable checkout."""
import os
import tempfile
import unittest
from pathlib import Path

from cloneparity.gitutil import reusable_tree


class ReuseRootTests(unittest.TestCase):
    def test_root_symlink_is_not_reusable(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "target"
            target.mkdir()
            self.assertTrue(reusable_tree(target))
            link = Path(tmp) / "link"
            try:
                link.symlink_to(target, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("directory symlinks unavailable")
            self.assertFalse(reusable_tree(link))

    @unittest.skipIf(os.name == "nt", "POSIX directory permissions")
    def test_readonly_root_is_not_reusable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "checkout"
            root.mkdir()
            root.chmod(0o555)
            try:
                self.assertFalse(reusable_tree(root))
            finally:
                root.chmod(0o755)
