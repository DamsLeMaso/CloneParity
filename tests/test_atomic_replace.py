"""Atomic replacements must not overwrite a file changed by another writer."""
from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cloneparity.workspace import _digest_bytes, atomic_replace


def stat_view(st, **changes):
    values = {name: getattr(st, name, 0) for name in
              ("st_dev", "st_ino", "st_mode", "st_size", "st_nlink",
               "st_mtime_ns", "st_ctime_ns")}
    values["st_file_attributes"] = getattr(st, "st_file_attributes", 0)
    values.update(changes)
    return SimpleNamespace(**values)


class AtomicReplaceConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.target = self.base / "target.txt"

    def test_in_place_change_during_write_is_detected(self):
        self.target.write_bytes(b"old")
        expected = self.target.lstat()
        real_write = os.write
        changed = [False]

        def write_then_change(fd, data):
            result = real_write(fd, data)
            if not changed[0]:
                changed[0] = True
                self.target.write_bytes(b"new")
            return result

        with patch("cloneparity.workspace.os.write", side_effect=write_then_change):
            with self.assertRaises(OSError):
                atomic_replace(self.target, b"payload", expected, label="test")
        self.assertTrue(changed[0])
        self.assertEqual(self.target.read_bytes(), b"new")
        self.assertEqual([p.name for p in self.base.iterdir()], ["target.txt"])

    def test_content_digest_mismatch_is_detected(self):
        self.target.write_bytes(b"old")
        expected_digest = _digest_bytes(b"old")
        self.target.write_bytes(b"new")
        with self.assertRaises(OSError):
            atomic_replace(self.target, b"payload", self.target.lstat(), label="test",
                           expected_digest=expected_digest)
        self.assertEqual(self.target.read_bytes(), b"new")
        self.assertEqual([p.name for p in self.base.iterdir()], ["target.txt"])

    def test_target_swapped_to_symlink_during_write_is_not_followed(self):
        outside = self.base / "outside.txt"
        outside.write_bytes(b"keep")
        self.target.write_bytes(b"old")
        expected = self.target.lstat()
        real_write = os.write
        swapped = [False]

        def write_then_swap(fd, data):
            result = real_write(fd, data)
            if not swapped[0]:
                swapped[0] = True
                self.target.unlink()
                try:
                    self.target.symlink_to(outside)
                except OSError:
                    self.skipTest("symlinks unavailable")
            return result

        with patch("cloneparity.workspace.os.write", side_effect=write_then_swap):
            with self.assertRaises(OSError):
                atomic_replace(self.target, b"payload", expected, label="test")
        self.assertTrue(swapped[0])
        self.assertEqual(outside.read_bytes(), b"keep")
        self.assertTrue(self.target.is_symlink())
        self.assertEqual(sorted(p.name for p in self.base.iterdir()),
                         ["outside.txt", "target.txt"])

    def test_new_target_appearing_during_write_is_not_overwritten(self):
        real_write = os.write
        appeared = [False]

        def write_then_create(fd, data):
            result = real_write(fd, data)
            if not appeared[0]:
                appeared[0] = True
                self.target.write_bytes(b"appeared")
            return result

        with patch("cloneparity.workspace.os.write", side_effect=write_then_create):
            with self.assertRaises(OSError):
                atomic_replace(self.target, b"payload", None, label="test")
        self.assertTrue(appeared[0])
        self.assertEqual(self.target.read_bytes(), b"appeared")
        self.assertEqual([p.name for p in self.base.iterdir()], ["target.txt"])

    def test_hard_linked_target_is_refused(self):
        outside = self.base / "outside.txt"
        outside.write_bytes(b"keep")
        try:
            os.link(outside, self.target)
        except OSError:
            self.skipTest("hard links unavailable")
        with self.assertRaises(OSError):
            atomic_replace(self.target, b"payload", self.target.lstat(), label="test")
        self.assertEqual(outside.read_bytes(), b"keep")
        self.assertEqual(sorted(p.name for p in self.base.iterdir()),
                         ["outside.txt", "target.txt"])

    def test_expected_reparse_point_is_refused(self):
        self.target.write_bytes(b"old")
        expected = stat_view(self.target.lstat(), st_file_attributes=0x400)
        with self.assertRaises(OSError):
            atomic_replace(self.target, b"payload", expected, label="test")
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertEqual([p.name for p in self.base.iterdir()], ["target.txt"])

    def test_reparse_point_seen_after_write_is_refused(self):
        self.target.write_bytes(b"old")
        expected = self.target.lstat()
        real_lstat = Path.lstat

        def lying_lstat(path, *args, **kwargs):
            st = real_lstat(path, *args, **kwargs)
            if path == self.target:
                return stat_view(st, st_file_attributes=0x400)
            return st

        with patch.object(Path, "lstat", lying_lstat):
            with self.assertRaises(OSError):
                atomic_replace(self.target, b"payload", expected, label="test")
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertEqual([p.name for p in self.base.iterdir()], ["target.txt"])

    def test_new_target_appearing_before_publish_is_not_overwritten(self):
        real_link = os.link

        def link_after_appearing(src, dst, *args, **kwargs):
            self.target.write_bytes(b"appeared")
            return real_link(src, dst, *args, **kwargs)

        with patch("cloneparity.workspace.os.link", side_effect=link_after_appearing):
            with self.assertRaises(OSError):
                atomic_replace(self.target, b"payload", None, label="test")
        self.assertEqual(self.target.read_bytes(), b"appeared")
        self.assertEqual([p.name for p in self.base.iterdir()], ["target.txt"])

    def test_mode_is_preserved_without_fchmod(self):
        self.target.write_bytes(b"old")
        self.target.chmod(0o640)
        expected = self.target.lstat()
        with patch.object(os, "fchmod", None, create=True):
            atomic_replace(self.target, b"payload", expected, label="test")
        self.assertEqual(self.target.read_bytes(), b"payload")
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode),
                         stat.S_IMODE(expected.st_mode))
        self.assertEqual([p.name for p in self.base.iterdir()], ["target.txt"])


if __name__ == "__main__":
    unittest.main()
