"""Real Git fixture for CLI and read-only MCP inference."""
from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from cloneparity.cli import main
from cloneparity.mcp import call_tool


class InferWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.write(".gitignore", "ignored.py\n")
        self.write("pkg/__init__.py", "")
        self.write("pkg/core.py", "raise RuntimeError('must never import')\n")
        self.write("tests/test_core.py", "import pkg.core\n")
        self.write("Core/Core.csproj", "<Project/>")
        self.write("Core/A.cs", "")
        self.write("App/App.csproj", '<Project><ProjectReference Include="../Core/Core.csproj"/></Project>')
        self.git("add", ".")
        self.git("commit", "-qm", "base")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def write(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")

    def invoke(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["infer", "--repo", str(self.root), *args])
        return code, json.loads(out.getvalue()) if out.getvalue().strip() else {}, err.getvalue()

    def test_cli_mcp_and_no_execution(self):
        self.write("pkg/core.py", "raise RuntimeError('still never import')\n")
        self.write("ignored.py", "import pkg.core\n")
        before = self.git("status", "--porcelain", "--ignored")
        code, data, err = self.invoke("--language", "python", "--graph")
        self.assertEqual(code, 0, err)
        self.assertEqual(data["affected_test_path_hints"], ["tests/test_core.py"])
        self.assertNotIn("ignored.py", data["dependencies"])
        self.assertTrue(data["full_validation_required"])
        self.assertTrue(data["source_unchanged"])
        reply = call_tool("cloneparity_infer", {"repo": str(self.root), "language": "python"})
        self.assertEqual(reply["structuredContent"]["affected"], data["affected"])
        self.assertNotIn("dependencies", reply["structuredContent"])
        mapped = call_tool("cloneparity_infer", {"repo": str(self.root), "language": "python", "graph": True})
        self.assertEqual(mapped["structuredContent"]["affected"], data["affected"])
        self.assertEqual(mapped["structuredContent"]["dependencies"], data["dependencies"])
        self.assertEqual(self.git("status", "--porcelain", "--ignored"), before)

    def test_dotnet_impact_and_budget(self):
        self.write("Core/A.cs", "class A {}")
        code, data, err = self.invoke("--language", "dotnet")
        self.assertEqual(code, 0, err)
        self.assertEqual(data["affected"], ["App/App.csproj", "Core/Core.csproj"])
        with patch("cloneparity.infer_workflow.MAX_FILES", 1):
            code, data, err = self.invoke("--language", "dotnet")
            self.assertEqual(code, 4)
            self.assertFalse(data)

    def test_deleted_and_invalid_root(self):
        (self.root / "pkg/core.py").unlink()
        code, data, err = self.invoke("--language", "python")
        self.assertEqual(code, 0, err)
        self.assertIn("pkg/core.py", data["unknown_paths"])
        self.assertIn("pkg/core.py", data["deleted_paths"])
        code, _, _ = self.invoke("--language", "python", "--source-root", "../outside")
        self.assertEqual(code, 4)


if __name__ == "__main__":
    unittest.main()
