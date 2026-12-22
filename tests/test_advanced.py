"""Experimental advanced workflows on real disposable Git repositories."""
from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.cli import main
from cloneparity.advanced import guardian_event, guardian_preview


class AdvancedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "source"
        self.root.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "core.autocrlf", "false")
        (self.root / "probe.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.head = self.git("rev-parse", "HEAD")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def invoke(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(args))
        return code, json.loads(out.getvalue()) if out.getvalue().strip() else {}, err.getvalue()

    def config(self, code=0):
        (self.root / "cloneparity.json").write_text(json.dumps({
            "schema": 1, "command": [sys.executable, "-c", f"raise SystemExit({code})"]
        }), encoding="utf-8")

    def event(self, active=False):
        return {"hook_event_name": "Stop", "stop_hook_active": active,
                "cwd": str(self.root), "command": "untrusted ignored event text"}

    def test_guardian_preview_and_pinned_contract(self):
        self.config()
        preview = guardian_preview(self.root)
        digest = preview["contract_sha256"]
        self.assertFalse(preview["installed"])
        self.assertFalse((self.root / ".claude").exists())
        self.assertFalse((self.root / ".codex").exists())
        self.assertEqual(preview["codex"]["fragment"], preview["claude"]["fragment"])
        with patch("cloneparity.advanced.prove") as run:
            self.config(1)
            data = guardian_event(self.event(), digest, self.root)
            self.assertEqual(data["decision"], "block")
            run.assert_not_called()

    def test_guardian_runs_and_bounds_continuation(self):
        self.config()
        digest = guardian_preview(self.root)["contract_sha256"]
        result = guardian_event(self.event(), digest, self.root)
        self.assertIn("configured test passed", result["systemMessage"])
        self.config(1)
        digest = guardian_preview(self.root)["contract_sha256"]
        self.assertEqual(guardian_event(self.event(), digest, self.root)["decision"], "block")
        result = guardian_event(self.event(True), digest, self.root)
        self.assertNotIn("decision", result)
        self.assertIn("not accepted", result["systemMessage"])

    def test_guardian_invalid_event_does_not_run(self):
        with patch("cloneparity.advanced.prove") as run:
            result = guardian_event({"hook_event_name": "Stop"}, "0" * 64, self.root)
            self.assertIn("not verified", result["systemMessage"])
            run.assert_not_called()

    def test_guardian_install_is_explicit_idempotent_and_preserves_settings(self):
        self.config()
        args = ("guardian", "--repo", str(self.root))
        code, data, err = self.invoke(*args, "--install")
        self.assertEqual(code, 4)
        self.assertFalse((self.root / ".codex").exists())
        code, data, err = self.invoke(*args, "--install", "--target", "codex")
        self.assertEqual(code, 0, err)
        self.assertEqual(data["installation"]["status"], "created")
        self.assertFalse(data["installation"]["runtime_trust_granted"])
        path = self.root / ".codex/hooks.json"
        original = path.read_bytes()
        code, data, err = self.invoke(*args, "--install", "--target", "codex")
        self.assertEqual(code, 0, err)
        self.assertEqual(data["installation"]["status"], "already_present")
        self.assertEqual(path.read_bytes(), original)
        self.config(1)
        code, data, err = self.invoke(*args, "--install", "--target", "codex")
        self.assertEqual(code, 4)
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse((self.root / ".claude").exists())

    def test_guardian_install_refuses_linked_directory(self):
        self.config()
        outside = self.root.parent / "outside"
        outside.mkdir()
        try:
            (self.root / ".claude").symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("directory symlinks unavailable")
        code, _, _ = self.invoke("guardian", "--repo", str(self.root),
                                 "--install", "--target", "claude")
        self.assertEqual(code, 4)
        self.assertEqual(list(outside.iterdir()), [])

    def test_guardian_refuses_invalid_project_and_unavailable_proof(self):
        self.config()
        digest = guardian_preview(self.root)["contract_sha256"]
        with patch("cloneparity.advanced.prove") as run:
            for cwd in (".", "", str(self.root.parent)):
                event = dict(self.event(), cwd=cwd)
                self.assertEqual(guardian_event(event, digest, self.root)["decision"], "block")
            run.assert_not_called()
        for result in (
                ({"snapshot_status": "passed", "source_unchanged": True, "cleanup_ok": False}, 0),
                ({"snapshot_status": "passed", "source_unchanged": False, "cleanup_ok": True}, 0)):
            with patch("cloneparity.advanced.prove", return_value=result):
                self.assertEqual(guardian_event(self.event(), digest, self.root)["decision"], "block")
        with patch("cloneparity.advanced.prove", side_effect=RuntimeError("private error")):
            response = guardian_event(self.event(), digest, self.root)
            self.assertEqual(response["decision"], "block")
            self.assertNotIn("private error", str(response))

    def test_guardian_contract_changes_during_proof(self):
        self.config()
        digest = guardian_preview(self.root)["contract_sha256"]
        def change(*args):
            self.config(1)
            return {"snapshot_status": "passed", "source_unchanged": True,
                    "cleanup_ok": True, "snapshot_sha256": "0" * 64}, 0
        with patch("cloneparity.advanced.prove", side_effect=change):
            self.assertEqual(guardian_event(self.event(), digest, self.root)["decision"], "block")

    def test_guardian_stdio_real_process_without_agent(self):
        import os
        self.config(1)
        digest = guardian_preview(self.root)["contract_sha256"]
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
        argv = [sys.executable, "-m", "cloneparity", "guardian-hook", "--contract", digest]
        for event, expected in ((self.event(), "block"), (self.event(True), None), ("{", None)):
            raw = event if isinstance(event, str) else json.dumps(event)
            proc = subprocess.run(argv, cwd=self.root, env=env, input=raw,
                                  capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            response = json.loads(proc.stdout)
            self.assertEqual(response.get("decision"), expected)
            self.assertNotIn("configured test passed", str(response))

    def test_patch_plan_stale_and_verified_without_source_changes(self):
        source_file = self.root / "probe.py"
        source_file.write_text("raise SystemExit(0)\n", encoding="utf-8")
        patchfile = self.root.parent / "fix.patch"
        patchfile.write_bytes(subprocess.check_output(["git", "diff", "--binary", "HEAD"], cwd=self.root))
        self.git("restore", "probe.py")
        digest = hashlib.sha256(patchfile.read_bytes()).hexdigest()
        args = ("verify-patch", "--repo", str(self.root), "--patch", str(patchfile),
                "--base", self.head, "--repeat", "1")
        code, data, err = self.invoke(*args, "--plan")
        self.assertEqual(code, 0, err)
        self.assertEqual(data["patch_sha256"], digest)
        code, data, err = self.invoke(*args, "--expect-patch", "0" * 64, "--",
                                      sys.executable, "probe.py")
        self.assertEqual(code, 2, err)
        self.assertEqual(data["status"], "stale_input")
        code, data, err = self.invoke(*args, "--expect-patch", digest, "--",
                                      sys.executable, "probe.py")
        self.assertEqual(code, 0, err)
        self.assertEqual(data["status"], "verified_improvement")
        self.assertTrue(data["cleanup_ok"])
        self.assertTrue(data["source_unchanged"])
        self.assertFalse(data["applied_to_source"])
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.head)

    def test_repair_missing_generates_only_verified_patch(self):
        (self.root / ".gitignore").write_text("missing.txt\n", encoding="utf-8")
        (self.root / "probe.py").write_text(
            "from pathlib import Path\nassert Path('missing.txt').read_text() == 'needed'\n",
            encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "missing dependency")
        head = self.git("rev-parse", "HEAD")
        (self.root / "missing.txt").write_text("needed", encoding="utf-8")
        target = self.root.parent / "repair.patch"
        args = ("repair-missing", "--repo", str(self.root), "--base", head,
                "--path", "missing.txt", "--repeat", "1")
        code, data, err = self.invoke(*args, "--plan")
        self.assertEqual(code, 0, err)
        selection = data["selection_sha256"]
        self.assertFalse(target.exists())
        code, data, err = self.invoke(*args, "--expect-selection", selection,
                                      "--output", str(target), "--", sys.executable, "probe.py")
        self.assertEqual(code, 0, err)
        self.assertTrue(data["patch_written"])
        self.assertTrue(data["source_unchanged"])
        self.assertTrue(data["cleanup_ok"])
        self.assertEqual(data["patch_sha256"], hashlib.sha256(target.read_bytes()).hexdigest())
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual((self.root / "missing.txt").read_text(), "needed")
        self.assertEqual(self.git("rev-parse", "HEAD"), head)

    def test_repair_missing_refuses_tracked_and_secret_files(self):
        for name in ("probe.py", ".env"):
            if name == ".env":
                (self.root / name).write_text("fixture", encoding="utf-8")
            code, _, _ = self.invoke("repair-missing", "--repo", str(self.root),
                                     "--base", self.head, "--path", name, "--plan")
            self.assertEqual(code, 4)

    def test_repair_stale_selection_never_writes_output(self):
        (self.root / "missing.txt").write_text("first", encoding="utf-8")
        target = self.root.parent / "repair.patch"
        args = ("repair-missing", "--repo", str(self.root), "--base", self.head,
                "--path", "missing.txt")
        code, data, err = self.invoke(*args, "--plan")
        self.assertEqual(code, 0, err)
        (self.root / "missing.txt").write_text("changed", encoding="utf-8")
        with patch("cloneparity.advanced._private_seed") as seed:
            code, result, err = self.invoke(*args, "--expect-selection", data["selection_sha256"],
                                            "--output", str(target), "--", sys.executable, "probe.py")
            self.assertEqual(code, 2, err)
            self.assertEqual(result["status"], "stale_selection")
            seed.assert_not_called()
        self.assertFalse(target.exists())

    def test_battle_different_base_refused_and_setup_not_a_win(self):
        right = self.root.parent / "right"
        self.git("worktree", "add", "--detach", str(right), self.head)
        self.addCleanup(lambda: self.git("worktree", "remove", "--force", str(right)))
        args = ("battle", "--left", str(self.root), "--right", str(right),
                "--repeat", "1")
        (self.root / "probe.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
        code, data, err = self.invoke(*args, "--setup", "exit 1", "--",
                                      sys.executable, "probe.py")
        self.assertEqual(code, 2, err)
        self.assertEqual(data["status"], "inconclusive")
        self.assertIsNone(data["winner"])
        subprocess.check_call(["git", "-c", "user.name=Fixture", "-c",
                               "user.email=fixture@example.invalid", "commit",
                               "--allow-empty", "-qm", "different base"], cwd=right)
        code, _, err = self.invoke(*args, "--plan")
        self.assertEqual(code, 4)

    def test_battle_same_base_and_no_false_winner(self):
        right = self.root.parent / "right"
        self.git("worktree", "add", "--detach", str(right), self.head)
        self.addCleanup(lambda: self.git("worktree", "remove", "--force", str(right)))
        (self.root / "probe.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
        args = ("battle", "--left", str(self.root), "--right", str(right),
                "--repeat", "1", "--", sys.executable, "probe.py")
        code, data, err = self.invoke(*args)
        self.assertEqual(code, 0, err)
        self.assertEqual(data["winner"], "left")
        self.assertTrue(data["source_unchanged"])
        (right / "probe.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
        code, data, err = self.invoke(*args)
        self.assertEqual(code, 0, err)
        self.assertEqual(data["status"], "both_passed")
        self.assertIsNone(data["winner"])


if __name__ == "__main__":
    unittest.main()
