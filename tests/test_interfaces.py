from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cloneparity.cli import main  # noqa: E402
from cloneparity.mcp import serve  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import TempRepo, requires  # noqa: E402

DEMO_LOCAL = {"local/a.txt": "a", "local/b.txt": "b", "local/noise.txt": "noise"}


class InterfaceTests(unittest.TestCase):
    def setUp(self):
        self.repo = TempRepo("local/\n", local=DEMO_LOCAL)

    def tearDown(self):
        self.repo.cleanup()

    def test_cli_reports(self):
        out = Path(tempfile.mkdtemp(dir=self.repo.tmp))
        argv = ["check", "--repo", str(self.repo.path), "--json", str(out / "r.json"),
                "--markdown", str(out / "r.md"), "--html", str(out / "r.html"), "--quiet", "--",
                *requires("local/a.txt", "local/b.txt"), "<script>x</script>"]
        stdout = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
            code = main(argv)
        self.assertEqual(code, 1)
        self.assertIn("required ignored: local/a.txt", stdout.getvalue())
        data = json.loads((out / "r.json").read_text(encoding="utf-8"))
        self.assertEqual([c["path"] for c in data["causes"]], ["local/a.txt", "local/b.txt"])
        self.assertTrue(data["confirmed"])
        self.assertEqual(data["exit_code"], 1)
        home = str(Path.home())
        for name in ("r.json", "r.md", "r.html"):
            text = (out / name).read_text(encoding="utf-8")
            self.assertNotIn(home, text, name)
            self.assertNotIn(home.replace("\\", "/"), text, name)
        markdown = (out / "r.md").read_text(encoding="utf-8")
        self.assertIn("Fresh clone is broken", markdown)
        self.assertIn("Suggested fix", markdown)
        page = (out / "r.html").read_text(encoding="utf-8")
        self.assertTrue(page.startswith("<!DOCTYPE html>"))
        self.assertNotIn("<script>x", page)
        self.assertIn("&lt;script&gt;x", page)

    def test_cli_usage_errors(self):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(["check", "--repo", str(self.repo.path)]), 4)
            self.assertEqual(main(["check", "--repo", self.repo.tmp, "--", "x"]), 4)  # not a repository
            self.assertEqual(main(["check", "--repo", str(self.repo.path), "--workdir",
                                   str(self.repo.path / "w"), "--", "x"]), 4)

    def test_cli_list(self):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(main(["list", "--repo", str(self.repo.path)]), 0)
        self.assertIn("ignored    local", stdout.getvalue())

    def test_mcp_protocol(self):
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "cloneparity_list", "arguments": {"repo": str(self.repo.path)}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "cloneparity_check", "arguments": {
                 "repo": str(self.repo.path), "command": requires_shell("local/b.txt")}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
             "params": {"name": "cloneparity_check", "arguments": {"repo": str(self.repo.path)}}},
            {"jsonrpc": "2.0", "id": 6, "method": "nope"},
        ]
        stdin = io.StringIO("\n".join(json.dumps(m) for m in messages) + "\nnot json\n")
        stdout = io.StringIO()
        serve(stdin, stdout)
        replies = [json.loads(line) for line in stdout.getvalue().splitlines()]
        by_id = {r["id"]: r for r in replies}
        self.assertEqual(len(replies), 7)  # no reply to the notification
        self.assertEqual(by_id[1]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual({t["name"] for t in by_id[2]["result"]["tools"]}, {"cloneparity_check", "cloneparity_list"})
        self.assertIn("ignored: local", by_id[3]["result"]["content"][0]["text"])
        check = by_id[4]["result"]
        self.assertFalse(check["isError"])
        self.assertEqual(check["structuredContent"]["status"], "broken")
        self.assertEqual([c["path"] for c in check["structuredContent"]["causes"]], ["local/b.txt"])
        self.assertTrue(by_id[5]["result"]["isError"])
        self.assertEqual(by_id[6]["error"]["code"], -32601)
        self.assertEqual(by_id[None]["error"]["code"], -32700)


def requires_shell(path: str) -> str:
    """A shell command string that succeeds when ``path`` exists."""
    exe = sys.executable
    quoted = f'"{exe}"' if " " in exe else exe
    return f"{quoted} -c \"import os,sys; sys.exit(0 if os.path.exists('{path}') else 1)\""


if __name__ == "__main__":
    unittest.main()
