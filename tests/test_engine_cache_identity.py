"""Engine cache and fingerprint reads/writes must not follow swapped links."""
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
from cloneparity.engine import Analyzer, _read_regular
from cloneparity.process import RunOutcome


def stat_view(st, **changes):
    values = {name: getattr(st, name) for name in
              ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")}
    values["st_file_attributes"] = getattr(st, "st_file_attributes", 0)
    values.update(changes)
    return SimpleNamespace(**values)


class EngineCacheIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.cache = self.base / "cache"
        self.cache.mkdir()

    def fake_engine(self):
        engine = Analyzer.__new__(Analyzer)
        engine.opts = SimpleNamespace(cache_dir=str(self.cache))
        engine._secret_values = []
        engine._warned = set()
        engine.warnings = []
        engine._memo = {}
        engine._memo_used = {}
        engine._memo_time = 0
        engine._disk_key = lambda key: "k"
        return engine

    def test_read_regular_rejects_swapped_symlink(self):
        original = self.base / "original"
        original.write_bytes(b"A" * 16)
        target = self.base / "target"
        target.write_bytes(b"B" * 16)
        link = self.base / "link"
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("symlinks unavailable")
        real_lstat = Path.lstat

        def lying_lstat(path):
            if Path(path) == link:
                return real_lstat(original)
            return real_lstat(path)

        with patch.object(Path, "lstat", lying_lstat):
            with self.assertRaises((ValueError, OSError)):
                _read_regular(link, 32)

    def test_read_regular_rejects_file_changed_during_read(self):
        path = self.base / "file"
        path.write_bytes(b"A" * 16)
        real_fstat = os.fstat
        calls = [0]

        def changing_fstat(fd):
            st = real_fstat(fd)
            calls[0] += 1
            if calls[0] == 2:
                return stat_view(st, st_mtime_ns=st.st_mtime_ns + 1)
            return st

        with patch("cloneparity.engine.os.fstat", side_effect=changing_fstat):
            with self.assertRaises(ValueError):
                _read_regular(path, 32)

    def test_file_digest_refuses_symlink_swapped_after_lstat(self):
        original = self.base / "original"
        original.write_bytes(b"good")
        target = self.base / "target"
        target.write_bytes(b"evil")
        link = self.base / "link"
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("symlinks unavailable")
        engine = self.fake_engine()
        st = original.lstat()
        with self.assertRaises((OSError, ValueError)):
            engine._file_digest(link, st)

    def test_disk_get_ignores_symlinked_cache_entry(self):
        target = self.base / "target.json"
        target.write_text(json.dumps({"phase": "baseline", "returncode": 0, "timed_out": False,
                                      "duration": 0.1, "output_tail": "x", "error": ""}),
                          encoding="utf-8")
        link = self.cache / "k.json"
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("symlinks unavailable")
        engine = self.fake_engine()
        self.assertIsNone(engine._disk_get(frozenset()))
        link.unlink()
        link.write_text(target.read_text(encoding="utf-8"), encoding="utf-8")
        self.assertEqual(engine._disk_get(frozenset())[0], "baseline")

    def test_save_memo_does_not_write_through_symlinked_temp(self):
        victim = self.base / "victim.txt"
        victim.write_text("KEEP", encoding="utf-8")
        tmp = self.cache / "digests.tmp"
        try:
            tmp.symlink_to(victim)
        except OSError:
            self.skipTest("symlinks unavailable")
        engine = self.fake_engine()
        engine._memo_used = {"entry": "digest"}
        engine._save_memo()
        self.assertEqual(victim.read_text(encoding="utf-8"), "KEEP")
        self.assertEqual(json.loads((self.cache / "digests.json").read_text(encoding="utf-8"))["entries"],
                         {"entry": "digest"})

    def test_disk_put_does_not_write_through_predictable_temp(self):
        victim = self.base / "victim.txt"
        victim.write_text("KEEP", encoding="utf-8")
        tmp = self.cache / f"k.{os.getpid()}.tmp"
        try:
            tmp.symlink_to(victim)
        except OSError:
            self.skipTest("symlinks unavailable")
        engine = self.fake_engine()
        engine._disk_put(frozenset(), "baseline", RunOutcome(0, False, 0.1, "output", ""))
        self.assertEqual(victim.read_text(encoding="utf-8"), "KEEP")
        self.assertEqual(json.loads((self.cache / "k.json").read_text(encoding="utf-8"))["phase"], "baseline")


if __name__ == "__main__":
    unittest.main()
