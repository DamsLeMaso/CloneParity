"""Attestation evidence reads must use the validated open file, never a swapped link."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.attestation import read


def stat_view(st, **changes):
    values = {name: getattr(st, name) for name in
              ("st_dev", "st_ino", "st_mode", "st_size", "st_nlink", "st_mtime_ns", "st_ctime_ns")}
    values["st_file_attributes"] = getattr(st, "st_file_attributes", 0)
    values.update(changes)
    return SimpleNamespace(**values)


class AttestationReadIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.original = base / "report.json"
        self.original.write_text('{"ok": true}', encoding="utf-8")
        self.other = base / "other.json"
        self.other.write_text('{"ok": false}', encoding="utf-8")  # same size
        self.link = base / "link.json"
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
                read(self.link)

    def test_file_changed_during_read_is_refused(self):
        real_fstat = os.fstat
        calls = [0]

        def changing_fstat(fd):
            st = real_fstat(fd)
            calls[0] += 1
            if calls[0] == 2:
                return stat_view(st, st_mtime_ns=st.st_mtime_ns + 1)
            return st

        with patch("cloneparity.attestation.os.fstat", side_effect=changing_fstat):
            with self.assertRaises(ValueError):
                read(self.original)

    def test_private_key_mode_change_after_lstat_is_refused(self):
        if os.name == "nt":
            self.skipTest("POSIX permission bits only")
        self.original.chmod(0o644)
        self.addCleanup(self.original.chmod, 0o600)
        real_lstat = Path.lstat
        st = real_lstat(self.original)

        def lying_lstat(path):
            if path == self.original:
                return stat_view(st, st_mode=0o100600)
            return real_lstat(path)

        with patch.object(Path, "lstat", lying_lstat):
            with self.assertRaises(ValueError):
                read(self.original, private=True)


if __name__ == "__main__":
    unittest.main()
