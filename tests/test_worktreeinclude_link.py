"""`.worktreeinclude` updates must never write through a symlink."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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

    def test_direct_write_refuses_hardlink(self):
        target = self.repo / ".worktreeinclude"
        target.unlink()
        try:
            os.link(self.outside, target)
        except OSError:
            self.skipTest("hard links unavailable")
        with self.assertRaises(OSError):
            write_worktreeinclude(self.repo, ["app.local.json"])
        self.assertEqual(self.outside.read_text(encoding="utf-8"), "keep me\n")

    def test_failed_write_keeps_existing_file_and_removes_temporary(self):
        target = self.repo / ".worktreeinclude"
        target.unlink()
        target.write_text("keep\n", encoding="utf-8")
        real_write = os.write

        def partial_then_fail(fd, data):
            if getattr(partial_then_fail, "called", False):
                raise OSError("disk full")
            partial_then_fail.called = True
            return real_write(fd, bytes(data)[:4])

        with patch("cloneparity.fix.os.write", side_effect=partial_then_fail):
            with self.assertRaises(OSError):
                write_worktreeinclude(self.repo, ["app.local.json"])
        self.assertEqual(target.read_text(encoding="utf-8"), "keep\n")
        self.assertEqual([p.name for p in self.repo.iterdir()], [".worktreeinclude"])


if __name__ == "__main__":
    unittest.main()
