"""A cancelled MCP tool call must not receive a result or error reply."""
from __future__ import annotations

import io
import json
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.engine import UsageError
from cloneparity.mcp import Server


class MCPCancelErrorTests(unittest.TestCase):
    def run_cancelled_error(self, exc):
        out = io.StringIO()
        server = Server(out)
        started = threading.Event()

        def failing(name, arguments, log=None, cancel=None):
            started.set()
            self.assertTrue(cancel.wait(5))
            raise exc

        with patch("cloneparity.mcp.call_tool", side_effect=failing), \
                patch("cloneparity.mcp.traceback.print_exc"):
            server.handle({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                           "params": {"name": "cloneparity_list", "arguments": {}}})
            self.assertTrue(started.wait(5))
            server.handle({"jsonrpc": "2.0", "method": "notifications/cancelled",
                           "params": {"requestId": 7}})
            server.shutdown(wait=5)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertFalse(any(r.get("id") == 7 for r in replies), out.getvalue())

    def test_cancelled_usage_error_has_no_reply(self):
        self.run_cancelled_error(UsageError("cancelled while validating"))

    def test_cancelled_internal_error_has_no_reply(self):
        self.run_cancelled_error(RuntimeError("cancelled internal failure"))


if __name__ == "__main__":
    unittest.main()
