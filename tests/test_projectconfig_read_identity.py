"""Project configuration reads must not follow a file swapped after validation."""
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
from cloneparity.projectconfig import CONFIG_LIMIT, _read, load_config


def stat_view(st, **changes):
    values = {name: getattr(st, name) for name in
              ("st_dev", "st_ino", "st_mode", "st_size", "st_nlink", "st_mtime_ns", "st_ctime_ns")}
    values["st_file_attributes"] = getattr(st, "st_file_attributes", 0)
    values.update(changes)
    return SimpleNamespace(**values)


class ProjectConfigReadIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.root = base / "repo"
        self.root.mkdir()
        self.original = base / "original.json"
        self.original.write_text('{"schema": 1, "command": ["true"]}', encoding="utf-8")
        self.swapped = base / "swapped.json"
        self.swapped.write_text('{"schema": 1, "command": ["echo", "swapped"]}', encoding="utf-8")
        self.link = self.root / "cloneparity.json"
        try:
            self.link.symlink_to(self.swapped)
        except OSError:
            self.skipTest("symlinks unavailable")

    def test_config_symlink_swapped_after_regular_check_is_refused(self):
        st = self.original.lstat()
        with patch("cloneparity.projectconfig._regular", return_value=st):
            with self.assertRaises(UsageError):
                load_config(self.root)

    def test_read_changed_during_read_is_refused(self):
        real_fstat = os.fstat
        calls = [0]

        def changing_fstat(fd):
            st = real_fstat(fd)
            calls[0] += 1
            if calls[0] == 2:
                return stat_view(st, st_mtime_ns=st.st_mtime_ns + 1)
            return st

        with patch("cloneparity.projectconfig.os.fstat", side_effect=changing_fstat):
            with self.assertRaises(UsageError):
                _read(self.original, CONFIG_LIMIT)


if __name__ == "__main__":
    unittest.main()
