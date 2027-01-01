"""Workspace snapshots must hash the file they validated, never a swapped symlink target."""
from __future__ import annotations

import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.workspace import _digest, snapshot


def stat_view(st, **changes):
    values = {name: getattr(st, name, 0) for name in
              ("st_dev", "st_ino", "st_mode", "st_size", "st_nlink",
               "st_mtime_ns", "st_ctime_ns")}
    values["st_file_attributes"] = getattr(st, "st_file_attributes", 0)
    values.update(changes)
    return SimpleNamespace(**values)


class _SwappingPool:
    def __init__(self, swap):
        self.swap = swap

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def map(self, fn, items, chunksize=1):
        self.swap()
        return [fn(item) for item in items]


class SnapshotIdentityTests(unittest.TestCase):
    def test_file_swapped_to_symlink_before_hash_is_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            root = base / "root"
            root.mkdir()
            victim = root / "state.txt"
            victim.write_text("local state", encoding="utf-8")
            outside = base / "outside.txt"
            outside.write_text("outside", encoding="utf-8")
            try:
                (root / "placeholder").symlink_to(outside)
            except OSError:
                self.skipTest("symlinks unavailable")
            (root / "placeholder").unlink()

            def swap():
                victim.unlink()
                victim.symlink_to(outside)

            with patch("cloneparity.workspace.ThreadPoolExecutor",
                       side_effect=lambda *a, **k: _SwappingPool(swap)):
                with self.assertRaises(OSError):
                    snapshot(root)

    def test_snapshot_rejects_reparse_point_after_directory_scan(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "root"
            root.mkdir()
            victim = root / "state.txt"
            victim.write_text("local state", encoding="utf-8")
            real_lstat = os.lstat
            scanned = [False]

            def lying_lstat(path):
                st = real_lstat(path)
                if Path(path) == victim and scanned[0]:
                    return stat_view(st, st_file_attributes=0x400)
                return st

            def pool(*args, **kwargs):
                scanned[0] = True
                return ThreadPoolExecutor(*args, **kwargs)

            with patch("cloneparity.workspace.os.lstat", side_effect=lying_lstat), \
                    patch("cloneparity.workspace.ThreadPoolExecutor", side_effect=pool):
                with self.assertRaises(OSError):
                    snapshot(root)

    def test_snapshot_hashes_files_in_batches(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "root"
            root.mkdir()
            for index in range(130):
                (root / f"file-{index:03}.txt").write_bytes(str(index).encode())
            found = snapshot(root)
            self.assertEqual(len(found), 131)
            self.assertTrue(all(state[0] == "file" for rel, state in found.items() if rel))

    def test_digest_with_expected_stamp_matches_and_rejects_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "file.bin"
            path.write_bytes(b"payload")
            expected = path.lstat()
            self.assertEqual(_digest(str(path), expected), _digest(str(path)))
            path.write_bytes(b"pay")
            with self.assertRaises(OSError):
                _digest(str(path), expected)
            path.write_bytes(b"payload and more")
            with self.assertRaises(OSError):
                _digest(str(path), expected)

    def test_digest_refuses_symlink_after_expected_stat(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            original = base / "original.bin"
            original.write_bytes(b"payload")
            target = base / "target.bin"
            target.write_bytes(b"payload")
            link = base / "link.bin"
            try:
                link.symlink_to(target)
            except OSError:
                self.skipTest("symlinks unavailable")
            with self.assertRaises(OSError):
                _digest(str(link), original.lstat())

    def test_digest_rejects_change_during_read(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "file.bin"
            path.write_bytes(b"payload")
            expected = path.lstat()
            real_fstat = os.fstat
            calls = [0]

            def changing_fstat(fd):
                st = real_fstat(fd)
                calls[0] += 1
                if calls[0] == 2:
                    return stat_view(st, st_mtime_ns=st.st_mtime_ns + 1)
                return st

            with patch("cloneparity.workspace.os.fstat", side_effect=changing_fstat):
                with self.assertRaises(OSError):
                    _digest(str(path), expected)


if __name__ == "__main__":
    unittest.main()
