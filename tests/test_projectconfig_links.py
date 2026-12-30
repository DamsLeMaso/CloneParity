"""Project configuration and guidance reads must reject hard links and reparse points."""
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
from cloneparity.engine import UsageError
from cloneparity.projectconfig import CONFIG_NAME, END, START, install_guidance, load_config


def stat_view(st, **changes):
    values = {name: getattr(st, name) for name in
              ("st_dev", "st_ino", "st_mode", "st_size", "st_nlink", "st_mtime_ns", "st_ctime_ns")}
    values["st_file_attributes"] = getattr(st, "st_file_attributes", 0)
    values.update(changes)
    return SimpleNamespace(**values)


class ProjectConfigLinkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.root = base / "repo"
        self.root.mkdir()
        self.outside = base / "outside"
        self.outside.mkdir()

    def test_hard_linked_config_is_refused(self):
        source = self.outside / CONFIG_NAME
        source.write_text(json.dumps({"schema": 1, "command": ["true"]}), encoding="utf-8")
        try:
            os.link(source, self.root / CONFIG_NAME)
        except OSError:
            self.skipTest("hard links unavailable")
        with self.assertRaises(UsageError):
            load_config(self.root)

    def test_reparse_point_config_is_refused(self):
        config = self.root / CONFIG_NAME
        config.write_text(json.dumps({"schema": 1, "command": ["true"]}), encoding="utf-8")
        real_lstat = Path.lstat

        def lying_lstat(path):
            st = real_lstat(path)
            if Path(path) == config:
                return stat_view(st, st_file_attributes=0x400)
            return st

        with patch.object(Path, "lstat", lying_lstat):
            with self.assertRaises(UsageError):
                load_config(self.root)

    def test_hard_linked_guidance_with_existing_markers_is_refused(self):
        source = self.outside / "AGENTS.md"
        source.write_text(START + "\n" + END + "\n", encoding="utf-8")
        try:
            os.link(source, self.root / "AGENTS.md")
        except OSError:
            self.skipTest("hard links unavailable")
        with self.assertRaises(UsageError):
            install_guidance(self.root, ["AGENTS.md"], apply=False)


if __name__ == "__main__":
    unittest.main()
