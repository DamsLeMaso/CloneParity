"""Graph cache reads must use the validated handle and reject swapped links."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.graph_cache import MAGIC, _load


def stat_view(st, **changes):
    values = {name: getattr(st, name) for name in
              ("st_dev", "st_ino", "st_mode", "st_size", "st_nlink", "st_mtime_ns", "st_ctime_ns")}
    values["st_file_attributes"] = getattr(st, "st_file_attributes", 0)
    values.update(changes)
    return SimpleNamespace(**values)


class GraphCacheIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.original = self.base / "original.json"
        self.original.write_text(json.dumps({"format": MAGIC, "key": "original"}), encoding="utf-8")
        self.target = self.base / "target.json"
        self.target.write_text(json.dumps({"format": MAGIC, "key": "attacker"}), encoding="utf-8")
        self.link = self.base / "cloneparity-graph-v1.json"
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
            with self.assertRaises((ValueError, OSError)):
                _load(self.link)

    def test_file_changed_during_read_is_refused(self):
        real_fstat = os.fstat
        calls = [0]

        def changing_fstat(fd):
            st = real_fstat(fd)
            calls[0] += 1
            if calls[0] == 2:
                return stat_view(st, st_mtime_ns=st.st_mtime_ns + 1)
            return st

        with patch("cloneparity.graph_cache.os.fstat", side_effect=changing_fstat):
            with self.assertRaises(ValueError):
                _load(self.original)


if __name__ == "__main__":
    unittest.main()
