"""Report writers must not follow a symlink and overwrite its target."""
from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main()
