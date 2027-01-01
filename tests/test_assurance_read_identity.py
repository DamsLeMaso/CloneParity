"""Policy and evidence reads must reject hard links and swapped files."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.assurance import _read
from cloneparity.engine import UsageError


def stat_view(st, **changes):
    values = {name: getattr(st, name) for name in
              ("st_dev", "st_ino", "st_mode", "st_size", "st_nlink", "st_mtime_ns", "st_ctime_ns")}
    values["st_file_attributes"] = getattr(st, "st_file_attributes", 0)
    values.update(changes)
    return SimpleNamespace(**values)


class AssuranceReadIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.root = base / "repo"
        self.root.mkdir()
        self.outside = base / "outside"
        self.outside.mkdir()
        self.policy = self.outside / "policy.json"
        self.policy.write_text("{}", encoding="utf-8")

    def test_hard_linked_policy_is_refused(self):
        linked = self.outside / "hard.json"
        try:
            os.link(self.policy, linked)
        except OSError:
            self.skipTest("hard links unavailable")
        with self.assertRaises(UsageError):
            _read(self.root, linked, 1024)

    def test_symlink_swapped_after_lstat_is_refused(self):
        target = self.outside / "other.json"
        target.write_text('{"swapped": true}', encoding="utf-8")
        link = self.outside / "link.json"
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("symlinks unavailable")
        real_lstat = Path.lstat

        def lying_lstat(path):
            if path == link:
                return real_lstat(self.policy)
            return real_lstat(path)

        with patch("cloneparity.assurance._external", side_effect=lambda root, path: Path(path).absolute()), \
                patch.object(Path, "lstat", lying_lstat):
            with self.assertRaises(UsageError):
                _read(self.root, link, 1024)

    def test_file_changed_during_read_is_refused(self):
        real_fstat = os.fstat
        calls = [0]

        def changing_fstat(fd):
            st = real_fstat(fd)
            calls[0] += 1
            if calls[0] == 2:
                return stat_view(st, st_mtime_ns=st.st_mtime_ns + 1)
            return st

        with patch("cloneparity.assurance.os.fstat", side_effect=changing_fstat):
            with self.assertRaises(UsageError):
                _read(self.root, self.policy, 1024)


if __name__ == "__main__":
    unittest.main()
