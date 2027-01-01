"""Secret scanning must invalidate stale cache entries and never follow swapped links."""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.secretscan import SecretGuard

FAKE_AWS = "AKIA" + "ABCDEFGHIJKLMNOP"


def stat_view(st, **changes):
    values = {name: getattr(st, name) for name in
              ("st_dev", "st_ino", "st_mode", "st_size", "st_nlink", "st_mtime_ns", "st_ctime_ns")}
    values["st_file_attributes"] = getattr(st, "st_file_attributes", 0)
    values.update(changes)
    return SimpleNamespace(**values)


class SecretGuardIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def test_cache_is_invalidated_when_same_size_file_is_replaced_with_same_mtime(self):
        target = self.base / "notes.txt"
        target.write_text("a" * len(FAKE_AWS), encoding="utf-8")
        guard = SecretGuard()
        self.assertIsNone(guard.reason("notes.txt", target))
        before = target.stat()
        if os.name == "nt":
            # NTFS ChangeTime advances on the coarse Windows clock (~15 ms).
            time.sleep(0.05)
        target.write_text(FAKE_AWS, encoding="utf-8")
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(guard.reason("notes.txt", target), "secret-like content (aws-access-key)")

    def test_symlink_swapped_after_lstat_is_not_followed(self):
        original = self.base / "original.txt"
        original.write_text("a" * len(FAKE_AWS), encoding="utf-8")
        secret = self.base / "secret.txt"
        secret.write_text(FAKE_AWS, encoding="utf-8")
        link = self.base / "notes.txt"
        try:
            link.symlink_to(secret)
        except OSError:
            self.skipTest("symlinks unavailable")
        real_lstat = os.lstat

        def lying_lstat(path):
            if Path(path) == link:
                return real_lstat(original)
            return real_lstat(path)

        guard = SecretGuard()
        with patch("cloneparity.secretscan.os.lstat", side_effect=lying_lstat):
            self.assertIsNone(guard.reason("notes.txt", link))

    def test_file_changed_during_scan_is_not_cached_as_safe(self):
        target = self.base / "notes.txt"
        target.write_text(FAKE_AWS, encoding="utf-8")
        real_fstat = os.fstat
        calls = [0]

        def changing_fstat(fd):
            st = real_fstat(fd)
            calls[0] += 1
            if calls[0] == 2:
                return stat_view(st, st_mtime_ns=st.st_mtime_ns + 1)
            return st

        guard = SecretGuard()
        with patch("cloneparity.secretscan.os.fstat", side_effect=changing_fstat):
            self.assertIsNone(guard.reason("notes.txt", target))


if __name__ == "__main__":
    unittest.main()
