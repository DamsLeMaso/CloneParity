"""`.worktreeinclude` updates must never write through a symlink."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.fix import apply_fixes, write_worktreeinclude


def stat_view(st, **changes):
    values = {name: getattr(st, name, 0) for name in
              ("st_dev", "st_ino", "st_mode", "st_size", "st_nlink",
               "st_mtime_ns", "st_ctime_ns")}
    values["st_file_attributes"] = getattr(st, "st_file_attributes", 0)
    values.update(changes)
    return SimpleNamespace(**values)


class WorktreeIncludeLinkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.repo = base / "repo"
        self.repo.mkdir()
        self.outside = base / "outside.txt"
        self.outside.write_text("keep me\n", encoding="utf-8")
        self.target = self.repo / ".worktreeinclude"

    def make_symlink(self):
        try:
            self.target.symlink_to(self.outside)
        except OSError:
            self.skipTest("symlinks unavailable")

    def test_direct_write_refuses_symlink(self):
        self.make_symlink()
        with self.assertRaises(OSError):
            write_worktreeinclude(self.repo, ["app.local.json"])
        self.assertEqual(self.outside.read_text(encoding="utf-8"), "keep me\n")

    def test_apply_fixes_reports_skipped_and_leaves_target(self):
        self.make_symlink()
        done = apply_fixes(self.repo, [{"kind": "ignored", "path": "app.local.json", "fix": "copy"}])
        self.assertEqual(done["worktreeinclude"], [])
        self.assertIn(".worktreeinclude", done["skipped"])
        self.assertEqual(self.outside.read_text(encoding="utf-8"), "keep me\n")
        self.assertTrue(os.path.islink(self.repo / ".worktreeinclude"))

    def test_direct_write_refuses_hardlink(self):
        target = self.target
        try:
            os.link(self.outside, target)
        except OSError:
            self.skipTest("hard links unavailable")
        with self.assertRaises(OSError):
            write_worktreeinclude(self.repo, ["app.local.json"])
        self.assertEqual(self.outside.read_text(encoding="utf-8"), "keep me\n")

    def test_failed_write_keeps_existing_file_and_removes_temporary(self):
        target = self.target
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

    def test_reparse_point_on_open_handle_is_refused(self):
        target = self.target
        target.write_text("keep\n", encoding="utf-8")
        real_fstat = os.fstat
        calls = [0]

        def lying_fstat(fd):
            st = real_fstat(fd)
            calls[0] += 1
            if calls[0] == 1:
                return stat_view(st, st_file_attributes=0x400)
            return st

        with patch("cloneparity.fix.os.fstat", side_effect=lying_fstat):
            with self.assertRaises(OSError):
                write_worktreeinclude(self.repo, ["app.local.json"])
        self.assertEqual(target.read_text(encoding="utf-8"), "keep\n")
        self.assertEqual([p.name for p in self.repo.iterdir()], [".worktreeinclude"])

    def test_reparse_point_after_read_is_refused(self):
        target = self.target
        target.write_text("keep\n", encoding="utf-8")
        real_fstat = os.fstat
        calls = [0]

        def lying_fstat(fd):
            st = real_fstat(fd)
            calls[0] += 1
            if calls[0] == 2:
                return stat_view(st, st_file_attributes=0x400)
            return st

        with patch("cloneparity.fix.os.fstat", side_effect=lying_fstat):
            with self.assertRaises(OSError):
                write_worktreeinclude(self.repo, ["app.local.json"])
        self.assertEqual(target.read_text(encoding="utf-8"), "keep\n")

    def test_reparse_point_from_lstat_is_refused(self):
        target = self.target
        target.write_text("keep\n", encoding="utf-8")
        real_lstat = Path.lstat

        def lying_lstat(path, *args, **kwargs):
            st = real_lstat(path, *args, **kwargs)
            if path == target:
                return stat_view(st, st_file_attributes=0x400)
            return st

        with patch.object(Path, "lstat", lying_lstat):
            with self.assertRaises(OSError):
                write_worktreeinclude(self.repo, ["app.local.json"])
        self.assertEqual(target.read_text(encoding="utf-8"), "keep\n")

    def test_creates_missing_file_atomically(self):
        added = write_worktreeinclude(self.repo, ["app.local.json"])
        self.assertEqual(added, ["app.local.json"])
        self.assertEqual(self.target.read_text(encoding="utf-8"),
                         "# added by cloneparity\napp.local.json\n")
        self.assertEqual([p.name for p in self.repo.iterdir()], [".worktreeinclude"])

    def test_file_replaced_between_lstat_and_open_is_refused(self):
        target = self.target
        target.write_text("keep\n", encoding="utf-8")
        real_open = os.open
        swapped = [False]

        def swap_then_open(path, flags, *args, **kwargs):
            if not swapped[0] and Path(path) == target:
                swapped[0] = True
                target.unlink()
                target.write_text("other\n", encoding="utf-8")
            return real_open(path, flags, *args, **kwargs)

        with patch("cloneparity.fix.os.open", side_effect=swap_then_open):
            with self.assertRaises(OSError):
                write_worktreeinclude(self.repo, ["app.local.json"])
        self.assertTrue(swapped[0])
        self.assertEqual(target.read_text(encoding="utf-8"), "other\n")
        self.assertEqual([p.name for p in self.repo.iterdir()], [".worktreeinclude"])

    def test_change_between_read_and_replace_keeps_concurrent_content(self):
        target = self.target
        target.write_text("keep\n", encoding="utf-8")
        from cloneparity import fix
        real_read = fix._read_worktreeinclude

        def read_then_change(path):
            st, text = real_read(path)
            target.write_text("keep\nconcurrent\n", encoding="utf-8")
            return st, text

        with patch("cloneparity.fix._read_worktreeinclude", side_effect=read_then_change):
            with self.assertRaises(OSError):
                write_worktreeinclude(self.repo, ["app.local.json"])
        self.assertEqual(target.read_text(encoding="utf-8"), "keep\nconcurrent\n")
        self.assertEqual([p.name for p in self.repo.iterdir()], [".worktreeinclude"])


if __name__ == "__main__":
    unittest.main()
