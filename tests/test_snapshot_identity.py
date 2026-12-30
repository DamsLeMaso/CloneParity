"""Workspace snapshots must hash the file they validated, never a swapped symlink target."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.workspace import snapshot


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


if __name__ == "__main__":
    unittest.main()
