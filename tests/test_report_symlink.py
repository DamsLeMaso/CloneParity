"""Report writers must not follow a symlink and overwrite its target."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.report import write_reports


class ReportSymlinkTests(unittest.TestCase):
    def test_json_report_refuses_symlink_target(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            outside = base / "outside.txt"
            outside.write_text("keep me\n", encoding="utf-8")
            link = base / "report.json"
            try:
                link.symlink_to(outside)
            except OSError:
                self.skipTest("symlinks unavailable")
            with patch("cloneparity.report.to_json", return_value="{}"):
                with self.assertRaises(OSError):
                    write_reports(object(), json_path=str(link))
            self.assertEqual(outside.read_text(encoding="utf-8"), "keep me\n")

    def test_failed_report_write_keeps_previous_report(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            target = base / "report.json"
            target.write_text('{"old": true}\n', encoding="utf-8")
            real_write = os.write

            def partial_then_fail(fd, data):
                if getattr(partial_then_fail, "called", False):
                    raise OSError("disk full")
                partial_then_fail.called = True
                return real_write(fd, bytes(data)[:4])

            with patch("cloneparity.report.to_json", return_value='{"new": true}'), \
                    patch("cloneparity.report.os.write", side_effect=partial_then_fail):
                with self.assertRaises(OSError):
                    write_reports(object(), json_path=str(target))
            self.assertEqual(target.read_text(encoding="utf-8"), '{"old": true}\n')
            self.assertEqual([p.name for p in base.iterdir()], ["report.json"])


if __name__ == "__main__":
    unittest.main()
