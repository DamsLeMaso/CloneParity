"""Patch and Guardian reads must not follow a file swapped after validation."""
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
from cloneparity.advanced import _read_patch, guardian_install
from cloneparity.engine import UsageError


def stat_view(st, **changes):
    values = {name: getattr(st, name) for name in
              ("st_dev", "st_ino", "st_mode", "st_size", "st_nlink", "st_mtime_ns", "st_ctime_ns")}
    values["st_file_attributes"] = getattr(st, "st_file_attributes", 0)
    values.update(changes)
    return SimpleNamespace(**values)


class AdvancedReadIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def test_patch_symlink_swapped_after_lstat_is_refused(self):
        original = self.base / "original.patch"
        original.write_bytes(b"diff --git a/x b/x")
        target = self.base / "target.patch"
        target.write_bytes(b"EVIL --git a/x b/x")
        link = self.base / "fix.patch"
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("symlinks unavailable")
        real_lstat = Path.lstat

        def lying_lstat(path):
            if Path(path) == link:
                return real_lstat(original)
            return real_lstat(path)

        with patch("cloneparity.advanced.is_link", return_value=False), \
                patch.object(Path, "lstat", lying_lstat):
            with self.assertRaises(UsageError):
                _read_patch(link)

    def test_patch_changed_during_read_is_refused(self):
        patchfile = self.base / "fix.patch"
        patchfile.write_bytes(b"diff --git a/x b/x")
        real_fstat = os.fstat
        calls = [0]

        def changing_fstat(fd):
            st = real_fstat(fd)
            calls[0] += 1
            if calls[0] == 2:
                return stat_view(st, st_mtime_ns=st.st_mtime_ns + 1)
            return st

        with patch("cloneparity.advanced.os.fstat", side_effect=changing_fstat):
            with self.assertRaises(UsageError):
                _read_patch(patchfile)

    def test_guardian_existing_settings_swapped_after_lstat_is_refused(self):
        root = self.base / "repo"
        (root / ".codex").mkdir(parents=True)
        fragment = {"hooks": {"Stop": []}}
        payload = (json.dumps(fragment, indent=2, ensure_ascii=True) + "\n").encode()
        target = self.base / "outside-hooks.json"
        target.write_bytes(payload)
        link = root / ".codex" / "hooks.json"
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("symlinks unavailable")
        preview = {"claude": {"path": ".claude/settings.local.json", "fragment": fragment},
                   "codex": {"path": ".codex/hooks.json", "fragment": fragment}}
        real_lstat = Path.lstat

        def lying_lstat(path):
            if Path(path) == link:
                return real_lstat(target)
            return real_lstat(path)

        with patch("cloneparity.advanced.repo_root", return_value=root), \
                patch("cloneparity.advanced.guardian_preview", return_value=preview), \
                patch("cloneparity.advanced.is_link", return_value=False), \
                patch.object(Path, "lstat", lying_lstat):
            with self.assertRaises(UsageError):
                guardian_install(root, "codex")


if __name__ == "__main__":
    unittest.main()
