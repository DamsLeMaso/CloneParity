"""Workflow manifest and comparison reads must not follow a swapped link."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.workflow import _read_manifest, _signature


class WorkflowReadIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "repo"
        self.root.mkdir()
        self.original = self.root / "package.json"
        self.original.write_text('{"scripts": {"test": "safe"}}', encoding="utf-8")
        self.other = self.root / "other.json"
        self.other.write_text('{"scripts": {"test": "swapped"}}', encoding="utf-8")
        self.link = self.root / "link.json"
        try:
            self.link.symlink_to(self.other)
        except OSError:
            self.skipTest("symlinks unavailable")

    def lying_lstat(self):
        real_lstat = Path.lstat

        def lying(path):
            if path == self.link:
                return real_lstat(self.original)
            return real_lstat(path)

        return patch.object(Path, "lstat", lying)

    def test_manifest_swapped_to_symlink_is_unavailable(self):
        with patch("cloneparity.workflow._safe_path", return_value=self.link), self.lying_lstat():
            self.assertIsNone(_read_manifest(self.root, "package.json"))

    def test_signature_swapped_to_symlink_is_unavailable(self):
        analyzer = SimpleNamespace(repo=self.root, guard=SimpleNamespace(reason=lambda *a: None))
        with patch("cloneparity.workflow._safe_path", return_value=self.link), self.lying_lstat():
            self.assertIsNone(_signature(analyzer, "package.json"))


if __name__ == "__main__":
    unittest.main()
