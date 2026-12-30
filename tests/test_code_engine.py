"""Tests for the zero-dependency code-understanding engine."""
from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from cloneparity.astquery import ast_search
from cloneparity.cli import main
from cloneparity.codeindex import build_index, clear_caches
from cloneparity.codesearch import (
    ContextLedger, estimate_tokens, get_retriever, tokenize_code, use_ledger,
)
from cloneparity.engine import UsageError
from cloneparity.mcp import Server, TOOLS, call_tool

FILES = {
    "pkg/__init__.py": "",
    "pkg/core.py": (
        '"""Core engine."""\n'
        "import os\n"
        "from .helpers import load\n\n"
        "class Engine:\n"
        "    def __init__(self, path):\n"
        "        self.path = path\n"
        "    def run(self, value):\n"
        "        return load(self.path) + value\n\n"
        "def compute(a: int, b: int = 2) -> int:\n"
        "    total = a + b\n"
        "    return total\n"
    ),
    "pkg/helpers.py": "def load(path):\n    return open(path).read()\n",
    "pkg/raise.py": "raise RuntimeError('must never execute')\n",
    "web/app.ts": (
        'import { load } from "./util";\n'
        "export interface Config { name: string }\n"
        "export function greet(name: string): string {\n"
        '  return "hi " + name;\n'
        "}\n"
        "export class Widget {\n"
        '  render(x: number) { return greet("x"); }\n'
        "}\n"
        'const a = greet("a");\n'
        'const b = greet("b");\n'
    ),
    "web/util.ts": "export function load(x: string) { return x; }\n",
    "native/lib.rs": (
        "use crate::math::add;\n"
        "pub mod math;\n"
        "pub struct Point { pub x: i32 }\n"
        "pub fn run(x: i32) -> i32 {\n"
        "    let y = add(x, 1);\n"
        "    y + 1\n"
        "}\n"
    ),
    "native/math.rs": "pub fn add(a: i32, b: i32) -> i32 { a + b }\n",
    "server/main.go": (
        "package main\n"
        'import "example.com/app/store"\n'
        "type Server struct{}\n"
        "func (s *Server) Start() int { return 1 }\n"
        "func helper() {}\n"
    ),
    "dotnet/Program.cs": "namespace App { public class Worker { public int Run() { return 1; } } }\n",
    "java/Main.java": "package app; public class Main { public static int run() { return 1; } }\n",
    "c/util.c": '#include "util.h"\nint add(int a, int b) { return a + b; }\n',
    "c/util.h": "int add(int a, int b);\n",
    "docs/guide.md": "# Guide\n\n## Install\nUse compute.\n",
    "data/config.json": '{"compute": true, "load": "helpers"}\n',
    "ignored.py": "def ignored(): pass\n",
}


class CodeEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        clear_caches()
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        cls.outside = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.outside.cleanup)
        secret = Path(cls.outside.name) / "secret.py"
        secret.write_text("def secret(): pass\n", encoding="utf-8")
        for name, value in FILES.items():
            path = cls.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value, encoding="utf-8")
        (cls.root / "blob.bin").write_bytes(b"\x00\x01\x02abc")
        (cls.root / ".gitignore").write_text("ignored.py\n", encoding="utf-8")
        try:
            (cls.root / "link.py").symlink_to(secret)
        except (OSError, NotImplementedError):
            pass
        cls.git("init", "-q")
        cls.git("config", "user.name", "Fixture")
        cls.git("config", "user.email", "fixture@example.invalid")
        cls.git("config", "commit.gpgsign", "false")
        cls.git("add", ".")
        cls.git("commit", "-qm", "base")
        cls.index = build_index(cls.root, cache=False)
        cls.retriever = get_retriever(cls.root, cache=False)[1]

    @classmethod
    def tearDownClass(cls):
        clear_caches()

    @classmethod
    def git(cls, *args):
        return subprocess.check_output(["git", *args], cwd=cls.root, text=True).strip()

    def test_index_languages_symbols_and_safety(self):
        summary = self.index.summary()
        self.assertEqual(summary["files"], 15)
        self.assertEqual(summary["languages"]["python"], 4)
        self.assertEqual(summary["languages"]["typescript"], 2)
        self.assertEqual(summary["languages"]["rust"], 2)
        self.assertIn("link.py", self.index.skipped)
        self.assertEqual(self.index.skipped["link.py"], "link or reparse point")
        self.assertNotIn("ignored.py", self.index.files)
        self.assertNotIn("blob.bin", self.index.files)
        self.assertEqual([s["qualname"] for s in self.index.find_symbols("Engine")], ["Engine"])
        self.assertEqual([s["qualname"] for s in self.index.find_symbols("compute")], ["compute"])
        self.assertIn("Server.Start", [s["qualname"] for s in self.index.find_symbols("Start")])
        self.assertIn("App.Worker.Run", [s["qualname"] for s in self.index.find_symbols("Run")])
        self.assertIn("Widget.render", [s["qualname"] for s in self.index.find_symbols("render")])
        # Source files are parsed, never imported: this module raises at import.
        self.assertIn("pkg/raise.py", self.index.files)
        self.assertEqual(self.index.files["pkg/raise.py"]["symbols"], [])
        # Parent symlink components are refused too.
        from cloneparity.codeindex import _read_regular
        (self.root / "linked_dir").symlink_to(Path(self.outside.name), target_is_directory=True)
        self.addCleanup(lambda: (self.root / "linked_dir").unlink(missing_ok=True))
        self.assertEqual(_read_regular(self.root, "linked_dir/secret.py", 1000),
                         (None, "link or reparse point"))

    def test_import_and_call_graph(self):
        self.assertIn("pkg/helpers.py", self.index.dependencies("pkg/core.py"))
        self.assertIn("pkg/core.py", self.index.dependents("pkg/helpers.py"))
        self.assertIn("web/util.ts", self.index.dependencies("web/app.ts"))
        self.assertIn("native/math.rs", self.index.dependencies("native/lib.rs"))
        self.assertIn("c/util.h", self.index.dependencies("c/util.c"))
        # Common names do not create cross-language call edges.
        self.assertNotIn("web/util.ts", self.index.edges.get("pkg/core.py", {}))
        self.assertNotIn("native/math.rs", self.index.edges.get("c/util.c", {}))

    def test_cache_hits_and_invalidates(self):
        first = build_index(self.root, cache=True)
        second = build_index(self.root, cache=True)
        self.assertIs(first, second)
        path = self.root / "cached.py"
        path.write_text("def before(): pass\n", encoding="utf-8")
        try:
            before = build_index(self.root, cache=True)
            self.assertEqual([s["name"] for s in before.find_symbols("before")], ["before"])
            path.write_text("def after_symbol(): pass\n", encoding="utf-8")
            after = build_index(self.root, cache=True)
            self.assertIsNot(before, after)
            self.assertEqual([s["name"] for s in after.find_symbols("after_symbol")], ["after_symbol"])
            self.assertEqual(after.find_symbols("before"), [])
        finally:
            path.unlink(missing_ok=True)

    def test_ast_python_structural_and_token_languages(self):
        found = ast_search(self.index, "return $x + $y", "python")
        self.assertEqual(found["engine"], "ast")
        self.assertEqual(found["count"], 1)
        self.assertEqual(found["matches"][0]["symbol"], "Engine.run")
        multi = ast_search(self.index, "total = $a + $b\nreturn $total", "python")
        self.assertEqual(multi["count"], 1)
        self.assertEqual(multi["matches"][0]["symbol"], "compute")
        star = ast_search(self.index, "def $f($a, $b): $*body", "python")
        self.assertEqual(star["count"], 3)
        names = {m["captures"]["f"] for m in star["matches"]}
        self.assertEqual(names, {"__init__", "run", "compute"})
        ts = ast_search(self.index, "greet($x)", "typescript")
        self.assertEqual(ts["engine"], "tokens")
        self.assertEqual(ts["count"], 3)
        self.assertEqual({m["path"] for m in ts["matches"]}, {"web/app.ts"})
        rust = ast_search(self.index, "fn $name($*args) $*ret { $*body }", "rust")
        self.assertGreaterEqual(rust["count"], 1)
        with self.assertRaises(UsageError):
            ast_search(self.index, "def broken(:", "python")
        with self.assertRaises(UsageError):
            ast_search(self.index, "   ")

    def test_tokenizer_estimator_and_ranking_signals(self):
        self.assertEqual(tokenize_code("parseHTTP_response"), ["parse", "http", "response"])
        self.assertEqual(estimate_tokens(""), 0)
        self.assertEqual(estimate_tokens("abcd"), 1)
        self.assertEqual(estimate_tokens("abcde"), 2)
        ranked = self.retriever.search("Engine run", limit=4, detail="signature", budget=1200)
        self.assertEqual(ranked["data"]["results"][0]["path"], "pkg/core.py")
        self.assertLessEqual(ranked["data"]["metrics"]["tokens_used"], 1200)
        self.assertGreater(ranked["data"]["metrics"]["saved_percent"], 0)
        # path filter and language filter
        py = self.retriever.search("load", language="python", limit=5, detail="summary")
        self.assertTrue(all(r["language"] == "python" for r in py["data"]["results"]))
        path = self.retriever.search("load", path_prefix="web/", limit=5, detail="summary")
        self.assertTrue(all(r["path"].startswith("web/") for r in path["data"]["results"]))
        kind = self.retriever.search("Engine", kind="class", limit=5, detail="summary")
        self.assertIn("pkg/core.py", [r["path"] for r in kind["data"]["results"]])
        rrf = self.retriever.search("Engine run", fusion="rrf", limit=4, detail="summary")
        self.assertEqual(rrf["data"]["fusion"], "rrf")
        self.assertEqual(rrf["data"]["results"][0]["path"], "pkg/core.py")
        with self.assertRaises(UsageError):
            self.retriever.search("Engine", fusion="bogus")
        with self.assertRaises(UsageError):
            self.retriever.search("Engine", budget=1)
        with self.assertRaises(UsageError):
            self.retriever.search("Engine", detail="bogus")

    def test_map_budget_and_structure(self):
        mapped = self.retriever.repo_map(budget=400, max_files=20, max_symbols=3)
        self.assertLessEqual(mapped["data"]["metrics"]["tokens_used"], 400)
        self.assertGreater(mapped["data"]["count"], 0)
        self.assertLess(mapped["data"]["metrics"]["tokens_used"],
                        mapped["data"]["metrics"]["whole_repo_tokens"])
        self.assertIn("repo map", mapped["text"])
        focused = self.retriever.repo_map("Engine run", budget=500, max_files=5)
        self.assertEqual(focused["data"]["files"][0]["path"], "pkg/core.py")
        with self.assertRaises(UsageError):
            self.retriever.repo_map(max_files=0)
        with self.assertRaises(UsageError):
            self.retriever.repo_map(budget=10)

    def test_symbol_context_and_dedupe_ledger(self):
        symbol = self.retriever.symbol("compute", budget=1200)
        self.assertEqual(symbol["data"]["matches"][0]["path"], "pkg/core.py")
        self.assertIn("def compute", symbol["data"]["matches"][0]["signature"])
        self.assertIn("return total", symbol["data"]["matches"][0]["code"])
        self.assertIn("dependencies", symbol["data"]["matches"][0])
        missing = self.retriever.symbol("comput", budget=500)
        self.assertEqual(missing["data"]["matches"], [])
        self.assertIn("compute", [s["qualname"] for s in missing["data"]["suggestions"]])
        context = self.retriever.context(
            "how does the engine run", focus=["Engine.run"], budget=1200, detail="snippets", limit=1)
        self.assertLessEqual(context["data"]["metrics"]["tokens_used"], 1200)
        self.assertEqual(context["data"]["files"][0]["path"], "pkg/core.py")
        self.assertTrue(context["data"]["focus"][0]["resolved"])
        self.assertTrue(any(dep["path"] == "pkg/helpers.py" for dep in context["data"]["dependencies"]))
        ledger = ContextLedger()
        with use_ledger(ledger):
            first = self.retriever.search("compute", limit=2, detail="code", budget=1500, ledger=ledger)
            second = self.retriever.search("compute", limit=2, detail="code", budget=1500, ledger=ledger)
        self.assertGreaterEqual(first["data"]["metrics"]["deduplicated_items"], 0)
        self.assertGreaterEqual(second["data"]["metrics"]["deduplicated_items"], 1)
        self.assertIn("already sent", second["text"])
        self.assertGreater(ledger.snapshot()["deduped"], 0)
        # Budget fallback keeps signatures even when full code does not fit.
        tight = self.retriever.symbol("Engine", budget=300, detail="code")
        self.assertLessEqual(tight["data"]["metrics"]["tokens_used"], 300)
        self.assertLessEqual(estimate_tokens(tight["text"]), 300)

    def test_cli_commands(self):
        def invoke(*args):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = main([*args, "--repo", str(self.root)])
            return code, out.getvalue(), err.getvalue()

        code, out, err = invoke("map", "--budget", "400", "--max-files", "5")
        self.assertEqual(code, 0, err)
        self.assertIn("repo map", out)
        code, out, err = invoke("search", "Engine", "run", "--detail", "signature", "--limit", "3")
        self.assertEqual(code, 0, err)
        self.assertIn("pkg/core.py", out)
        code, out, err = invoke("symbol", "compute", "--budget", "800")
        self.assertEqual(code, 0, err)
        self.assertIn("def compute", out)
        code, out, err = invoke("ast", "return $x + $y", "--language", "python", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["count"], 1)
        code, out, err = invoke("context", "engine", "--focus", "Engine.run", "--budget", "600", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["files"][0]["path"], "pkg/core.py")
        code, out, err = invoke("search", "Engine", "--budget", "1")
        self.assertEqual(code, 4)
        self.assertIn("budget", err)

    def test_mcp_tools_and_session_dedupe(self):
        names = {tool["name"] for tool in TOOLS}
        for name in ("cloneparity_map", "cloneparity_search", "cloneparity_symbol",
                     "cloneparity_ast", "cloneparity_context"):
            self.assertIn(name, names)
        reply = call_tool("cloneparity_search", {"repo": str(self.root), "query": "Engine run",
                                                 "detail": "signature", "limit": 3, "budget": 900})
        self.assertFalse(reply["isError"])
        self.assertEqual(reply["structuredContent"]["results"][0]["path"], "pkg/core.py")
        mapped = call_tool("cloneparity_map", {"repo": str(self.root), "budget": 400, "max_files": 5})
        self.assertLessEqual(mapped["structuredContent"]["metrics"]["tokens_used"], 400)
        symbol = call_tool("cloneparity_symbol", {"repo": str(self.root), "name": "compute"})
        self.assertEqual(symbol["structuredContent"]["matches"][0]["path"], "pkg/core.py")
        ast_reply = call_tool("cloneparity_ast", {"repo": str(self.root),
                                                  "pattern": "greet($x)", "language": "typescript"})
        self.assertEqual(ast_reply["structuredContent"]["count"], 3)
        context = call_tool("cloneparity_context", {"repo": str(self.root), "query": "engine",
                                                    "focus": ["Engine.run"], "budget": 800})
        self.assertEqual(context["structuredContent"]["files"][0]["path"], "pkg/core.py")
        with self.assertRaises(ValueError):
            call_tool("cloneparity_search", {"repo": str(self.root), "query": " "})
        with self.assertRaises(ValueError):
            call_tool("cloneparity_context", {"repo": str(self.root), "query": " "})

        out = io.StringIO()
        server = Server(out)
        args = {"repo": str(self.root), "query": "compute", "detail": "code", "budget": 1500}
        for request_id in (1, 2):
            server.handle({"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                           "params": {"name": "cloneparity_search", "arguments": args}})
            server._workers[-1].join(timeout=10)
        server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}})
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        by_id = {reply.get("id"): reply for reply in replies}
        first = by_id[1]["result"]["structuredContent"]
        second = by_id[2]["result"]["structuredContent"]
        self.assertGreaterEqual(second["metrics"]["deduplicated_items"], 1)
        self.assertIn("already sent", by_id[2]["result"]["content"][0]["text"])
        listed = {tool["name"] for tool in by_id[3]["result"]["tools"]}
        self.assertIn("cloneparity_context", listed)
        self.assertGreaterEqual(first["metrics"]["tokens_used"], 1)

    def test_mcp_budget_caps_response_tokens(self):
        reply = call_tool("cloneparity_search", {"repo": str(self.root), "query": "Engine",
                                                 "detail": "code", "budget": 300, "limit": 10})
        text = reply["content"][0]["text"]
        self.assertLessEqual(estimate_tokens(text), 300)
        self.assertLessEqual(reply["structuredContent"]["metrics"]["tokens_used"], 300)


if __name__ == "__main__":
    unittest.main()
