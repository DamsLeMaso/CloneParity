"""Regression tests for the explicit workflow commands."""
from __future__ import annotations

import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.cli import main
from cloneparity.workflow import compare, detect_projects, doctor


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "repo"
        self.root.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.write(".gitignore", "local.txt\n")
        self.write("probe.py", "from pathlib import Path\nraise SystemExit(0 if Path('local.txt').exists() else 1)\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.write("local.txt", "local data")

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_detect_multiple_toolchains_and_lock(self):
        self.write("package.json", '{"scripts":{"test":"node test.js"}}')
        self.write("pnpm-lock.yaml", "lockfileVersion: 9")
        self.write("Cargo.toml", "[package]\nname='fixture'\n")
        self.write("Cargo.lock", "")
        self.write("Demo.sln", "")
        self.write("pom.xml", "<project/>")
        self.write("pyproject.toml", "[tool.pytest.ini_options]\n")
        found = {p["id"]: p for p in detect_projects(self.root)}
        self.assertEqual(set(found), {"node-pnpm", "rust", "dotnet", "java-maven", "python-pytest"})
        self.assertEqual(found["node-pnpm"]["setup"], "pnpm install --frozen-lockfile")
        self.assertEqual(found["rust"]["command"], ["cargo", "test", "--locked"])

    def test_doctor_is_read_only(self):
        self.write("package.json", '{"scripts":{"test":"exit 99"}}')
        before = self.git("status", "--porcelain", "--ignored")
        data = doctor(self.root)
        self.assertIn("local.txt", [c["path"] for c in data["inventory"]["candidates"]])
        self.assertEqual(data["projects"][0]["id"], "node-npm")
        self.assertEqual(before, self.git("status", "--porcelain", "--ignored"))
        code, output, _ = self.cli("doctor", "--repo", str(self.root))
        self.assertEqual(code, 0)
        self.assertIn("portability", json.loads(output))

    def test_compare_real_worktrees(self):
        other = self.root.parent / "other"
        self.git("worktree", "add", "--detach", str(other), "HEAD")
        try:
            (other / "local.txt").write_text("different", encoding="utf-8")
            self.write("left.txt", "only left")
            data = compare(self.root, other)
            self.assertTrue(data["same_head"])
            self.assertEqual(data["committed_differences"], [])
            self.assertIn("left.txt", data["local_only_left"])
            self.assertIn("local.txt", data["local_same_path_different"])
        finally:
            self.git("worktree", "remove", "--force", str(other))

    def test_compare_directory_is_unknown(self):
        other = self.root.parent / "other"
        self.git("worktree", "add", "--detach", str(other), "HEAD")
        try:
            self.write("folder/x.txt", "one")
            (other / "folder").mkdir()
            (other / "folder" / "x.txt").write_text("two")
            data = compare(self.root, other)
            self.assertIn("folder", data["local_same_path_uncompared"])
        finally:
            self.git("worktree", "remove", "--force", str(other))

    def test_gate_diagnoses_hidden_dependency(self):
        code, out, err = self.cli("gate", "--repo", str(self.root), "--", sys.executable, "probe.py")
        self.assertEqual(code, 1, err)
        result = json.loads(out)
        self.assertEqual(result["verify"]["status"], "broken")
        self.assertTrue(result["diagnosis"]["confirmed"])
        self.assertIn("local.txt", [c["path"] for c in result["diagnosis"]["causes"]])

    def test_gate_does_not_accept_old_head_with_dirty_work(self):
        self.write("probe.py", "raise SystemExit(0)\n")
        self.git("add", "probe.py")
        self.git("commit", "-qm", "passing head")
        self.write("probe.py", "raise SystemExit(1)\n")
        code, out, err = self.cli("gate", "--repo", str(self.root), "--", sys.executable, "probe.py")
        self.assertEqual(code, 2, err)
        self.assertEqual(json.loads(out)["acceptance"], "fresh_head_passed_but_uncommitted_work_not_validated")

    def test_verify_fix_without_modifying_source(self):
        args = [sys.executable, "-c", "from pathlib import Path; Path('local.txt').write_text('generated')"]
        setup = subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)
        code, out, err = self.cli("verify-fix", "--repo", str(self.root), "--proposed-setup", setup,
                                  "--", sys.executable, "probe.py")
        self.assertEqual(code, 0, err + out)
        self.assertTrue(json.loads(out)["verified"])
        self.assertEqual((self.root / "local.txt").read_text(), "local data")

    def test_lock_files_left_out_of_the_repository_are_not_used(self):
        self.write(".gitignore", "Cargo.lock\npackage-lock.json\nuv.lock\n")
        for name in ("Cargo.lock", "package-lock.json", "uv.lock", "Cargo.toml"):
            self.write(name, "")
        self.write("package.json", '{"scripts":{"test":"node test.js"}}')
        self.write("pyproject.toml", "[tool.pytest.ini_options]\n")
        found = {p["id"]: p for p in detect_projects(self.root)}
        self.assertEqual(found["rust"]["command"], ["cargo", "test"])
        self.assertIsNone(found["node-npm"]["setup"])
        self.assertEqual(found["python-pytest"]["command"], ["python", "-m", "pytest", "-q"])
        self.write(".gitignore", "")
        found = {p["id"]: p for p in detect_projects(self.root)}
        self.assertEqual(found["python-pytest"]["command"], ["uv", "run", "python", "-m", "pytest", "-q"])

    def test_ambiguous_detection_requires_selection(self):
        self.write("Cargo.toml", "")
        self.write("package.json", '{"scripts":{"test":"exit 99"}}')
        code, _, err = self.cli("doctor", "--repo", str(self.root), "--run")
        self.assertEqual(code, 4)
        self.assertIn("unique", err)

    def test_no_command_executed_without_run(self):
        code, _, err = self.cli("doctor", "--repo", str(self.root), "--", sys.executable, "probe.py")
        self.assertEqual(code, 4)
        self.assertIn("--run", err)


if __name__ == "__main__":
    unittest.main()
