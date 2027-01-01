from __future__ import annotations

import io
import json
import os
import subprocess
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
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(argv)
        self.assertEqual(code, 1)
        self.assertIn("ignored local/a.txt [fix: copy]", stdout.getvalue())
        self.assertIn(".worktreeinclude: local/a.txt", stdout.getvalue())
        data = json.loads((out / "r.json").read_text(encoding="utf-8"))
        self.assertEqual([c["path"] for c in data["causes"]], ["local/a.txt", "local/b.txt"])
        self.assertTrue(data["confirmed"])
        self.assertEqual(data["exit_code"], 1)
        home = str(Path.home())
        from cloneparity.cli import _progress
        with redirect_stderr(io.StringIO()) as progress:
            _progress(f"CloneParity: {Path.home() / 'repo'} @ abc")
        self.assertNotIn(home, progress.getvalue() + stderr.getvalue())
        self.assertIn("~", progress.getvalue())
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

    def test_sibling_option_reaches_the_engine(self):
        from cloneparity.mcp import _options
        self.assertEqual(list(_options({"repo": "r", "siblings": ["lib", "x=../y"]}, "c").siblings), ["lib", "x=../y"])
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            code = main(["verify", "--repo", str(self.repo.path), "--sibling", "missing", "--", "x"])
        self.assertEqual(code, 4)
        self.assertIn("missing", err.getvalue())

    def test_cli_list(self):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(main(["list", "--repo", str(self.repo.path)]), 0)
        self.assertIn("ignored    local", stdout.getvalue())
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(main(["list", "--json", "--repo", str(self.repo.path)]), 0)
        self.assertIn({"kind": "ignored", "path": "local"}, json.loads(stdout.getvalue())["candidates"])

    def test_cli_list_without_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q", tmp], check=True)
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                self.assertEqual(main(["list", "--repo", tmp]), 4)
        self.assertIn("no commit yet", stderr.getvalue())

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
        stdout = io.StringIO()

        def stdin():  # a client that keeps the pipe open until it has its 7 replies
            import time
            yield from (json.dumps(m) + "\n" for m in messages)
            yield "not json\n"
            deadline = time.monotonic() + 300
            while stdout.getvalue().count("\n") < 7 and time.monotonic() < deadline:
                time.sleep(0.1)

        serve(stdin(), stdout)
        replies = [json.loads(line) for line in stdout.getvalue().splitlines()]
        by_id = {r["id"]: r for r in replies}
        self.assertEqual(len(replies), 7)  # no reply to the notification
        self.assertEqual(by_id[1]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual({t["name"] for t in by_id[2]["result"]["tools"]},
                         {"cloneparity_check", "cloneparity_list", "cloneparity_verify", "cloneparity_assurance_plan", "cloneparity_infer", "cloneparity_prove", "cloneparity_coverage_plan",
                          "cloneparity_map", "cloneparity_search", "cloneparity_symbol", "cloneparity_ast", "cloneparity_context"})
        self.assertTrue(stdout.getvalue().isascii())
        self.assertIn("ignored: local", by_id[3]["result"]["content"][0]["text"])
        check = by_id[4]["result"]
        self.assertFalse(check["isError"])
        self.assertEqual(check["structuredContent"]["status"], "broken")
        self.assertEqual([c["path"] for c in check["structuredContent"]["causes"]], ["local/b.txt"])
        self.assertTrue(by_id[5]["result"]["isError"])
        self.assertEqual(by_id[6]["error"]["code"], -32601)
        self.assertEqual(by_id[None]["error"]["code"], -32700)

    def test_mcp_ping_and_cancel_during_a_call(self):
        import threading
        import time
        from cloneparity.mcp import Server
        out = io.StringIO()
        server = Server(out)
        slow = f'"{sys.executable}" -c "import time; time.sleep(60)"'
        server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "cloneparity_verify", "arguments": {"repo": str(self.repo.path), "command": slow},
            "_meta": {"progressToken": "p"}}})
        time.sleep(2)
        server.handle({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        self.assertIn('"id": 2', out.getvalue())  # answered while the analysis runs
        start = time.monotonic()
        server.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}})
        server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "cloneparity_list", "arguments": {"repo": str(self.repo.path), "exclude": "x"}}})
        server.shutdown(wait=30)
        self.assertLess(time.monotonic() - start, 30)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertFalse(any(r.get("id") == 1 for r in replies))  # no response to a cancelled request
        self.assertTrue(any(r.get("method") == "notifications/progress" for r in replies))
        bad = next(r for r in replies if r.get("id") == 3)
        self.assertTrue(bad["result"]["isError"])  # a string where an array is expected
        self.assertEqual(threading.active_count(), 1)

    def test_mcp_eof_stops_running_calls(self):
        import threading
        import time
        slow = f'"{sys.executable}" -c "import time; time.sleep(60)"'
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "cloneparity_verify", "arguments": {"repo": str(self.repo.path), "command": slow}}}

        def stdin():  # the client sends one call, waits, then closes the pipe
            yield json.dumps(call) + "\n"
            time.sleep(2)

        start = time.monotonic()
        serve(stdin(), io.StringIO())
        self.assertLess(time.monotonic() - start, 30)  # the 60 s command was killed
        self.assertEqual(threading.active_count(), 1)

    def test_cli_output_error_is_not_a_verdict(self):
        import signal
        before = signal.getsignal(signal.SIGTERM)
        missing = Path(tempfile.mkdtemp(dir=self.repo.tmp))  # a directory: the report cannot be written there
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            code = main(["check", "--repo", str(self.repo.path), "--quiet", "--json", str(missing),
                         "--", requires_shell("local/a.txt")])
        self.assertEqual(code, 4)  # broken would be 1: a lost report must not read as a verdict
        self.assertIn("could not write", err.getvalue())
        self.assertEqual(signal.getsignal(signal.SIGTERM), before)  # handlers restored

    @unittest.skipUnless(os.name == "nt", "Windows console events")
    def test_ctrl_break_stops_a_running_command(self):
        import signal
        import subprocess
        import time
        root = str(Path(__file__).resolve().parents[1])
        cmd = [sys.executable, "-m", "cloneparity", "verify", "--repo", str(self.repo.path), "--quiet", "--",
               sys.executable, "-c", "import time; time.sleep(60)"]
        proc = subprocess.Popen(cmd, cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        time.sleep(5)
        start = time.monotonic()
        proc.send_signal(signal.CTRL_BREAK_EVENT)
        code = proc.wait(timeout=90)
        self.assertEqual(code, 130)
        self.assertLess(time.monotonic() - start, 20)  # not after the 60 s command

    def test_cli_write_worktreeinclude(self):
        target = self.repo.path / ".worktreeinclude"
        target.write_text("# mine\n/local/a.txt", encoding="utf-8")  # no final newline
        cmd = requires_shell("local/a.txt") + " && " + requires_shell("local/b.txt")
        for _ in range(2):  # the second run must not add duplicates
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                code = main(["check", "--repo", str(self.repo.path), "--quiet", "--no-output",
                             "--write-worktreeinclude", "--", cmd])
            self.assertEqual(code, 1)
        lines = target.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[:2], ["# mine", "/local/a.txt"])
        self.assertEqual(lines.count("/local/a.txt"), 1)  # an anchored line already covers local/a.txt
        self.assertNotIn("local/a.txt", lines)
        self.assertEqual(lines.count("local/b.txt"), 1)  # no leading `/`: Orca skips such lines

    def test_cli_unconfirmed_result_does_not_write_worktreeinclude(self):
        from unittest import mock
        from cloneparity.engine import Analyzer
        analyze = Analyzer.analyze

        def unconfirmed(analyzer):
            result = analyze(analyzer)
            result.confirmed = False  # as when repeated runs disagree
            return result

        with mock.patch.object(Analyzer, "analyze", unconfirmed), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            code = main(["check", "--repo", str(self.repo.path), "--quiet", "--no-output",
                         "--write-worktreeinclude", "--", requires_shell("local/a.txt")])
        self.assertEqual(code, 1)
        self.assertFalse((self.repo.path / ".worktreeinclude").exists())
        self.assertIn("not confirmed", err.getvalue())

    def test_cli_refuses_a_temporary_directory_inside_the_repository(self):
        from unittest import mock
        inside = self.repo.path / "local" / "tmp"
        inside.mkdir(parents=True)
        with mock.patch.object(tempfile, "tempdir", str(inside)), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            code = main(["verify", "--repo", str(self.repo.path), "--quiet", "--", requires_shell("local/a.txt")])
        self.assertEqual(code, 4)
        self.assertIn("outside the repository", err.getvalue())
        self.assertEqual(list(inside.iterdir()), [])

    def test_cli_usage_error_exits_4(self):
        for argv in (["check", "--no-such-option", "--", "true"], ["check", "--timeout", "abc", "--", "true"], []):
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(main(argv), 4, argv)  # 2 would read as "inconclusive"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--help"]), 0)


def requires_shell(path: str) -> str:
    """A shell command string that succeeds when ``path`` exists."""
    exe = sys.executable
    quoted = f'"{exe}"' if " " in exe else exe
    return f"{quoted} -c \"import os,sys; sys.exit(0 if os.path.exists('{path}') else 1)\""


if __name__ == "__main__":
    unittest.main()


class PackagingTests(unittest.TestCase):
    """The MCP Registry entry must stay in step with the package."""

    def test_server_json_matches_the_package(self):
        from cloneparity import __version__
        root = Path(__file__).resolve().parents[1]
        server = json.loads((root / "server.json").read_text(encoding="utf-8"))
        import re
        # The registry/plugin use SemVer; Python distributions use PEP 440.
        expected_semver = re.sub(r"(\d)([ab]|rc)(\d+)$",
                                 lambda m: m[1] + "-" + {"a": "alpha", "b": "beta", "rc": "rc"}[m[2]] + "." + m[3],
                                 __version__)
        self.assertEqual(server["version"], expected_semver)
        self.assertEqual([p["version"] for p in server["packages"]], [__version__])
        self.assertLessEqual(len(server["description"]), 100)  # registry limit
        self.assertIn(f"<!-- mcp-name: {server['name']} -->", (root / "README.md").read_text(encoding="utf-8"))
        pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn(f'version = "{__version__}"', pyproject)
        plugin = json.loads((root / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin["version"], expected_semver)
        # The Action promises the root of the checkout, also with `working-directory` in a subfolder.
        self.assertIn('"$CP_MODE" --cwd . ', (root / "action.yml").read_text(encoding="utf-8"))
        market = json.loads((root / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual([e["name"] for e in market["plugins"]], [plugin["name"]])
        mcp = json.loads((root / ".mcp.json").read_text(encoding="utf-8"))
        # Never pinned: the plugin is installed from `main`, whose version may not be on PyPI yet.
        self.assertEqual(mcp["mcpServers"]["cloneparity"]["args"], ["cloneparity", "mcp"])
        self.assertIn(f'version = "{__version__}"', (root / "uv.lock").read_text(encoding="utf-8"))
