"""Atomic replacements must not overwrite a file changed by another writer."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.workspace import _digest_bytes, atomic_replace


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


if __name__ == "__main__":
    unittest.main()
