"""Tests for reusable project configuration and optional agent guidance."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.cli import main
from cloneparity.projectconfig import CONFIG_NAME, START
from cloneparity.report import clean_text


class ProjectConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        (self.root / "probe.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
        self.git("add", "probe.py")
        self.git("commit", "-qm", "base")

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def cli(self, action, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main([action, "--repo", str(self.root), *args])
        return code, out.getvalue(), err.getvalue()

    def init(self, *args):
        return self.cli("init", *args, "--", sys.executable, "probe.py")

    def test_preview_and_no_overwrite(self):
        code, out, err = self.init("--dry-run")
        self.assertEqual(code, 0, err)
        self.assertFalse(json.loads(out)["written"])
        self.assertFalse((self.root / CONFIG_NAME).exists())
        code, out, err = self.init()
        self.assertEqual(code, 0, err)
        original = (self.root / CONFIG_NAME).read_bytes()
        code, _, err = self.init()
        self.assertEqual(code, 4)
        self.assertIn("already exists", err)
        self.assertEqual((self.root / CONFIG_NAME).read_bytes(), original)

    def test_config_run_and_json(self):
        self.assertEqual(self.init()[0], 0)
        self.git("add", CONFIG_NAME)
        self.git("commit", "-qm", "configure")
        code, out, err = self.cli("run", "--plan")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["command"], [clean_text(sys.executable), "probe.py"])
        self.assertFalse(json.loads(out)["executed"])
        code, out, err = self.cli("run")
        self.assertEqual(code, 0, err)
        self.assertIn("FRESH HEAD PASSED", out)
        code, out, err = self.cli("run", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["acceptance"], "fresh_head_passed")

    def test_report_and_summary_use_one_run(self):
        self.assertEqual(self.init()[0], 0)
        self.git("add", CONFIG_NAME)
        self.git("commit", "-qm", "configure")
        with tempfile.TemporaryDirectory() as output:
            target = Path(output) / "report.json"
            code, out, err = self.cli("run", "--report", str(target))
            self.assertEqual(code, 0, err)
            self.assertIn("FRESH HEAD PASSED", out)
            data = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(data["acceptance"], "fresh_head_passed")
            self.assertEqual(len(data["verify"]["experiments"]), 1)
            original = target.read_bytes()
            self.assertEqual(self.cli("run", "--report", str(target))[0], 4)
            self.assertEqual(target.read_bytes(), original)
        self.assertEqual(self.cli("run", "--report", str(self.root / "report.json"))[0], 4)
        self.assertFalse((self.root / "report.json").exists())

    def test_explicit_command_overrides_invalid_config(self):
        (self.root / CONFIG_NAME).write_text("not JSON", encoding="utf-8")
        code, _, err = self.cli("run", "--plan")
        self.assertEqual(code, 4)
        self.assertIn("invalid cloneparity.json", err)
        code, out, err = self.cli("run", "--plan", "--", sys.executable, "probe.py")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["command"], [clean_text(sys.executable), "probe.py"])

    def test_invalid_schema_rejected(self):
        for value in ({"schema": True, "command": ["python"]},
                      {"schema": 1, "command": []},
                      {"schema": 1, "command": ["python"], "unknown": 2},
                      {"schema": 1, "command": ["python"], "setup": ["python"]}):
            (self.root / CONFIG_NAME).write_text(json.dumps(value), encoding="utf-8")
            self.assertEqual(self.cli("run", "--plan")[0], 4)

    def test_agent_preview_and_idempotent_install(self):
        existing = b"# Existing project instructions\r\nKeep this.\r\n"
        (self.root / "AGENTS.md").write_bytes(existing)
        code, out, err = self.cli("agents")
        self.assertEqual(code, 0, err)
        self.assertFalse(json.loads(out)["applied"])
        self.assertEqual((self.root / "AGENTS.md").read_bytes(), existing)
        self.assertFalse((self.root / "CLAUDE.md").exists())
        code, out, err = self.cli("agents", "--install")
        self.assertEqual(code, 0, err)
        installed = (self.root / "AGENTS.md").read_bytes()
        self.assertTrue(installed.startswith(existing))
        self.assertEqual(installed.count(START.encode()), 1)
        self.assertTrue((self.root / "CLAUDE.md").is_file())
        self.assertEqual(self.cli("agents", "--install")[0], 0)
        self.assertEqual((self.root / "AGENTS.md").read_bytes(), installed)

    def test_malformed_guidance_does_not_modify_other_file(self):
        (self.root / "CLAUDE.md").write_text(START, encoding="utf-8")
        self.assertEqual(self.cli("agents", "--install")[0], 4)
        self.assertFalse((self.root / "AGENTS.md").exists())

    def test_linked_config_refused(self):
        target = self.root / "outside.json"
        target.write_text("unchanged", encoding="utf-8")
        try:
            (self.root / CONFIG_NAME).symlink_to(target)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.assertEqual(self.init()[0], 4)
        self.assertEqual(self.cli("run", "--plan")[0], 4)
        self.assertEqual(target.read_text(encoding="utf-8"), "unchanged")

    def test_summary_is_read_only(self):
        code, out, err = self.cli("doctor", "--summary")
        self.assertEqual(code, 0, err)
        self.assertIn("no tests executed", out)
        self.assertFalse((self.root / CONFIG_NAME).exists())


if __name__ == "__main__":
    unittest.main()
