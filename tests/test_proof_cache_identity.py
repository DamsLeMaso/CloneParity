"""Proof cache reads must not follow a swapped link or accept changing bytes."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.proof_cache import _regular


def stat_view(st, **changes):
    values = {name: getattr(st, name) for name in
              ("st_dev", "st_ino", "st_mode", "st_size", "st_nlink", "st_mtime_ns", "st_ctime_ns")}
    values["st_file_attributes"] = getattr(st, "st_file_attributes", 0)
    values.update(changes)
    return SimpleNamespace(**values)


class ProofCacheIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.original = self.base / "original"
        self.original.write_bytes(b"A" * 16)
        self.target = self.base / "target"
        self.target.write_bytes(b"B" * 16)
        self.link = self.base / "receipt"
        try:
            self.link.symlink_to(self.target)
        except OSError:
            self.skipTest("symlinks unavailable")

    def test_symlink_swapped_after_regular_check_is_refused(self):
        real_lstat = Path.lstat

        def lying_lstat(path):
            if Path(path) == self.link:
                return real_lstat(self.original)
            return real_lstat(path)

        with patch.object(Path, "lstat", lying_lstat):
            with self.assertRaises(ValueError):
                _regular(self.link, 32)

    def test_file_changed_during_read_is_refused(self):
        real_fstat = os.fstat
        calls = [0]

        def changing_fstat(fd):
            st = real_fstat(fd)
            calls[0] += 1
            if calls[0] == 2:
                return stat_view(st, st_mtime_ns=st.st_mtime_ns + 1)
            return st

        with patch("cloneparity.proof_cache.os.fstat", side_effect=changing_fstat):
            with self.assertRaises(ValueError):
                _regular(self.original, 32)


if __name__ == "__main__":
    unittest.main()
