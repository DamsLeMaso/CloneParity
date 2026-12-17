"""Real repository fixtures for MCP proof plan, exact execution and cancellation."""
import io
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.mcp import Server, call_tool


class MCPProofTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for args in (("init", "-q"), ("config", "user.name", "Fixture"),
                     ("config", "user.email", "fixture@example.invalid")):
            subprocess.check_call(["git", *args], cwd=self.root)
        (self.root / "probe.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
        subprocess.check_call(["git", "add", "."], cwd=self.root)
        subprocess.check_call(["git", "commit", "-qm", "base"], cwd=self.root)
        (self.root / "probe.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
        self.args = {"repo": str(self.root), "argv": [sys.executable, "probe.py"], "against_head": True}

    def call(self, **kwargs):
        return call_tool("cloneparity_prove", dict(self.args, **kwargs))["structuredContent"]

    def test_plan_and_exact_execution(self):
        plan = self.call()
        self.assertFalse(plan["executed"])
        stale = self.call(execute=True, expect_contract=plan["contract_sha256"], repeat=2)
        self.assertEqual(stale["status"], "stale_or_unapproved_contract")
        self.assertFalse(stale["executed"])
        result = self.call(execute=True, expect_contract=plan["contract_sha256"])
        self.assertEqual(result["comparison"], "observed_improvement")
        self.assertTrue(result["cleanup_ok"])
        self.assertTrue(result["source_unchanged"])
        (self.root / "probe.py").write_text("raise SystemExit(2)\n", encoding="utf-8")
        stale = self.call(execute=True, expect_contract=plan["contract_sha256"])
        self.assertFalse(stale["executed"])

    def test_cancel_before_command_and_no_reply(self):
        args = dict(self.args, argv=[sys.executable, "-c", "import time; time.sleep(60)"])
        plan = call_tool("cloneparity_prove", args)["structuredContent"]
        args.update(execute=True, expect_contract=plan["contract_sha256"])
        out = io.StringIO()
        server = Server(out)
        started = threading.Event()
        from cloneparity.proof import _execute
        def enter(*a, **kw):
            started.set()
            return _execute(*a, **kw)
        with patch("cloneparity.proof._execute", side_effect=enter):
            server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "cloneparity_prove", "arguments": args}})
            try:
                self.assertTrue(started.wait(30))
                time.sleep(.2)
                server.handle({"jsonrpc": "2.0", "method": "notifications/cancelled",
                               "params": {"requestId": 1}})
            finally:
                server.shutdown(wait=30)
        self.assertFalse(any(json.loads(line).get("id") == 1 for line in out.getvalue().splitlines()))
        self.assertTrue(all(not worker.is_alive() for worker in server._workers))


if __name__ == "__main__":
    unittest.main()
