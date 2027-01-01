"""Inference reads must open the validated regular file without following links."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.engine import UsageError
from cloneparity.infer_workflow import _read


def stat_view(st, **changes):
    values = {name: getattr(st, name) for name in
              ("st_dev", "st_ino", "st_mode", "st_size", "st_nlink", "st_mtime_ns", "st_ctime_ns")}
    values["st_file_attributes"] = getattr(st, "st_file_attributes", 0)
    values.update(changes)
    return SimpleNamespace(**values)


class InferReadIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "repo"
        self.root.mkdir()
        self.original = self.root / "original.py"
        self.original.write_bytes(b"pass")
        self.target = self.base / "target.py"
        self.target.write_bytes(b"evil")
        self.link = self.root / "core.py"
        try:
            self.link.symlink_to(self.target)
        except OSError:
            self.skipTest("symlinks unavailable")

    def test_symlink_swapped_after_lstat_is_refused(self):
        real_lstat = Path.lstat

        def lying_lstat(path):
            if Path(path) == self.link:
                return real_lstat(self.original)
            return real_lstat(path)

        with patch("cloneparity.infer_workflow._path", return_value=self.link), \
                patch("cloneparity.infer_workflow.is_link", return_value=False), \
                patch.object(Path, "lstat", lying_lstat):
            with self.assertRaises(UsageError):
                _read(self.root, "core.py", 1024)

    def test_file_changed_during_read_is_refused(self):
        real_fstat = os.fstat
        calls = [0]

        def changing_fstat(fd):
            st = real_fstat(fd)
            calls[0] += 1
            if calls[0] == 2:
                return stat_view(st, st_mtime_ns=st.st_mtime_ns + 1)
            return st

        with patch("cloneparity.infer_workflow.os.fstat", side_effect=changing_fstat):
            with self.assertRaises(UsageError):
                _read(self.root, "original.py", 1024)


if __name__ == "__main__":
    unittest.main()
