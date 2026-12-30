"""`.worktreeinclude` updates must never write through a symlink."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.fix import apply_fixes, write_worktreeinclude


class WorktreeIncludeLinkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.repo = base / "repo"
        self.repo.mkdir()
        self.outside = base / "outside.txt"
        self.outside.write_text("keep me\n", encoding="utf-8")
        try:
            (self.repo / ".worktreeinclude").symlink_to(self.outside)
        except OSError:
            self.skipTest("symlinks unavailable")

    def test_direct_write_refuses_symlink(self):
        with self.assertRaises(OSError):
            write_worktreeinclude(self.repo, ["app.local.json"])
        self.assertEqual(self.outside.read_text(encoding="utf-8"), "keep me\n")

    def test_apply_fixes_reports_skipped_and_leaves_target(self):
        done = apply_fixes(self.repo, [{"kind": "ignored", "path": "app.local.json", "fix": "copy"}])
        self.assertEqual(done["worktreeinclude"], [])
        self.assertIn(".worktreeinclude", done["skipped"])
        self.assertEqual(self.outside.read_text(encoding="utf-8"), "keep me\n")
        self.assertTrue(os.path.islink(self.repo / ".worktreeinclude"))


if __name__ == "__main__":
    unittest.main()
