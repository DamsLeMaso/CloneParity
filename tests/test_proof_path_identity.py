"""Proof snapshot paths must reject transitions, links and reparse points."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cloneparity.engine import UsageError
from cloneparity.proof import _file_info, _path


def stat_view(st, **changes):
    values = {name: getattr(st, name, 0) for name in
              ("st_dev", "st_ino", "st_mode", "st_size", "st_nlink",
               "st_mtime_ns", "st_ctime_ns")}
    values["st_file_attributes"] = getattr(st, "st_file_attributes", 0)
    values.update(changes)
    return SimpleNamespace(**values)


class ProofPathIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "repo"
        self.root.mkdir()
        self.file = self.root / "file.txt"
        self.file.write_bytes(b"abc")

    def test_reparse_point_component_is_refused(self):
        real_lstat = os.lstat

        def lying_lstat(path):
            st = real_lstat(path)
            if Path(path) == self.file:
                return stat_view(st, st_file_attributes=0x400)
            return st

        with patch("cloneparity.proof.os.lstat", side_effect=lying_lstat):
            with self.assertRaisesRegex(UsageError, "symlink or junction"):
                _path(self.root, "file.txt")

    def test_file_directory_transition_is_refused(self):
        with self.assertRaisesRegex(UsageError, "file/directory transition"):
            _path(self.root, "file.txt/child.txt")

    def test_missing_path_is_returned_for_the_caller_to_classify(self):
        self.assertEqual(_path(self.root, "missing.txt"), self.root / "missing.txt")
        self.assertEqual(_path(self.root, "missing/child.txt"),
                         self.root / "missing" / "child.txt")

    def test_file_info_rejects_reparse_point_after_read(self):
        real_lstat = Path.lstat
        calls = [0]

        def lying_lstat(path):
            st = real_lstat(path)
            calls[0] += 1
            if Path(path) == self.file and calls[0] >= 2:
                return stat_view(st, st_file_attributes=0x400)
            return st

        with patch.object(Path, "lstat", lying_lstat):
            with self.assertRaisesRegex(UsageError, "changed while being captured"):
                _file_info(self.file, "file.txt", 1024, False)

    def test_file_info_rejects_change_since_caller_stat(self):
        before = self.file.lstat()
        self.file.write_bytes(b"changed")
        with self.assertRaisesRegex(UsageError, "changed while being captured"):
            _file_info(self.file, "file.txt", 1024, False, before=before)


if __name__ == "__main__":
    unittest.main()
