"""Coverage-plan evidence reads must use the validated open file, never a swapped link."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.test_impact import _read_external


def stat_view(st, **changes):
    values = {name: getattr(st, name) for name in
              ("st_dev", "st_ino", "st_mode", "st_size", "st_nlink", "st_mtime_ns", "st_ctime_ns")}
    values["st_file_attributes"] = getattr(st, "st_file_attributes", 0)
    values.update(changes)
    return SimpleNamespace(**values)


class TestImpactReadIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.root = base / "repo"
        self.root.mkdir()
        self.original = self.root / "coverage.json"
        self.original.write_text('{"a": 1}', encoding="utf-8")
        self.other = self.root / "other.json"
        self.other.write_text('{"a": 2}', encoding="utf-8")  # same size, still inside root
        self.link = self.root / "link.json"
        try:
            self.link.symlink_to(self.other)
        except OSError:
            self.skipTest("symlinks unavailable")

    def test_symlink_swapped_after_lstat_is_refused(self):
        real_lstat = Path.lstat

        def lying_lstat(path):
            if path == self.link:
                return real_lstat(self.original)
            return real_lstat(path)

        with patch.object(Path, "lstat", lying_lstat):
            with self.assertRaises(ValueError):
                _read_external(self.root, self.link, 1024)

    def test_file_changed_during_read_is_refused(self):
        real_fstat = os.fstat
        calls = [0]

        def changing_fstat(fd):
            st = real_fstat(fd)
            calls[0] += 1
            if calls[0] == 2:
                return stat_view(st, st_mtime_ns=st.st_mtime_ns + 1)
            return st

        with patch("cloneparity.test_impact.os.fstat", side_effect=changing_fstat):
            with self.assertRaises(ValueError):
                _read_external(self.root, self.original, 1024)


if __name__ == "__main__":
    unittest.main()
