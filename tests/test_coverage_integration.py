"""CLI and MCP planning against actual committed fixture data."""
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

from cloneparity.cli import main
from cloneparity.mcp import call_tool


class CoverageIntegrationTests(unittest.TestCase):
    def test_exact_commit_cli_and_mcp_agree_without_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            root = directory / "repo"
            root.mkdir()
            def git(*args):
                return subprocess.check_output(["git", *args], cwd=root, text=True).strip()
            git("init", "-q")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            git("config", "core.autocrlf", "false")
            (root/"app.py").write_text("value = 1\n")
            git("add", ".")
            git("commit", "-qm", "base")
            base = git("rev-parse", "HEAD")
            (root/"app.py").write_text("value = 2\n")
            git("add", ".")
            git("commit", "-qm", "candidate")
            candidate = git("rev-parse", "HEAD")
            def external(name, value):
                path = directory/name
                path.write_bytes(json.dumps(value).encode())
                return str(path), hashlib.sha256(path.read_bytes()).hexdigest()
            policy, policy_pin = external("policy.json", dict(schema=1, base=base,
                          full=[sys.executable, "-c", "raise SystemExit(99)"], components={}))
            node = "tests/test_app.py::test_value"
            coverage, coverage_pin = external("coverage.json", {"meta": {"show_contexts": True},
                            "files": {"app.py": {"contexts": {"1": [node+"|run"]}}}})
            manifest, manifest_pin = external("manifest.json", dict(schema=1, base=base,
                            coverage_sha256=coverage_pin, tests={node: 20}))
            args = dict(repo=str(root), candidate=candidate, policy=policy, expect_policy=policy_pin,
                        coverage=coverage, manifest=manifest, expect_manifest=manifest_pin)
            cli = ["coverage-plan"]
            for key, value in args.items():
                cli.extend(["--"+key.replace("_", "-"), value])
            with patch("cloneparity.assurance.prove") as run:
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = main(cli)
                self.assertEqual(code, 2, err.getvalue())
                data = json.loads(out.getvalue())
                self.assertEqual(data["priority_tests"], [node])
                reply = call_tool("cloneparity_coverage_plan", args)
                self.assertEqual(reply["structuredContent"], data)
                self.assertFalse(data["executed"])
                self.assertTrue(data["full_validation_required"])
                run.assert_not_called()
            self.assertEqual(git("status", "--porcelain"), "")
