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


class CodeEngineAuditTests(unittest.TestCase):
    """Regression tests for parser, graph, ranking and MCP isolation defects."""

    def setUp(self):
        clear_caches()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.addCleanup(clear_caches)

    def write_repo(self, root: Path, files: dict[str, str]) -> None:
        for name, value in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value, encoding="utf-8")
        for args in (("init", "-q"), ("config", "user.name", "Fixture"),
                     ("config", "user.email", "fixture@example.invalid"),
                     ("config", "commit.gpgsign", "false"), ("add", "."), ("commit", "-qm", "base")):
            subprocess.check_call(["git", *args], cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def test_go_types_and_grouped_declarations(self):
        repo = self.root / "go"
        repo.mkdir()
        self.write_repo(repo, {"main.go": (
            "package main\n"
            "type Handler func(int) error\n"
            "type Alias = map[string]int\n"
            "type (\n"
            "    Config struct {\n"
            "        Name string\n"
            "    }\n"
            "    Store interface {\n"
            "        Get(key string) string\n"
            "    }\n"
            ")\n"
            "func later() {}\n"
        )})
        index = build_index(repo, cache=False)
        by_name = {s["name"]: s for s in index.file_symbols("main.go")}
        self.assertEqual(by_name["Handler"]["kind"], "type")
        self.assertEqual(by_name["Handler"]["end_line"], 2)
        self.assertEqual(by_name["Alias"]["kind"], "type")
        self.assertEqual(by_name["Alias"]["end_line"], 3)
        self.assertEqual(by_name["Config"]["kind"], "struct")
        self.assertEqual(by_name["Store"]["kind"], "interface")
        self.assertEqual(by_name["later"]["kind"], "function")
        self.assertEqual(by_name["later"]["line"], 12)
        self.assertEqual(by_name["later"]["end_line"], 12)

    def test_go_imports_resolve_top_level_package_dirs(self):
        repo = self.root / "gograph"
        repo.mkdir()
        self.write_repo(repo, {
            "cmd/main.go": 'package main\nimport "example.com/app/store"\nfunc main() {}\n',
            "store/store.go": "package store\nfunc Get() {}\n",
        })
        index = build_index(repo, cache=False)
        self.assertIn("store/store.go", index.dependencies("cmd/main.go"))

    def test_incremental_rename_and_delete_coherence(self):
        repo = self.root / "incr"
        repo.mkdir()
        self.write_repo(repo, {
            "pkg/old.py": "from .target import helper\n\ndef old_symbol():\n    return helper()\n",
            "pkg/target.py": "def helper():\n    return 1\n",
        })
        first = build_index(repo, cache=True)
        self.assertIn("pkg/target.py", first.dependencies("pkg/old.py"))
        self.assertTrue(first.find_symbols("old_symbol"))
        # Rename and delete without committing: old path disappears, new path
        # is indexed, and no stale symbol or graph edge survives.
        (repo / "pkg/old.py").rename(repo / "pkg/new.py")
        new_text = "from .target import helper\n\ndef new_symbol():\n    return helper()\n"
        (repo / "pkg/new.py").write_text(new_text, encoding="utf-8")
        second = build_index(repo, cache=True)
        self.assertNotIn("pkg/old.py", second.files)
        self.assertIn("pkg/new.py", second.files)
        self.assertEqual(second.find_symbols("old_symbol"), [])
        self.assertTrue(second.find_symbols("new_symbol"))
        self.assertNotIn("pkg/old.py", second.edges)
        self.assertIn("pkg/target.py", second.dependencies("pkg/new.py"))
        (repo / "pkg/target.py").unlink()
        third = build_index(repo, cache=True)
        self.assertNotIn("pkg/target.py", third.files)
        self.assertEqual(third.dependencies("pkg/new.py"), [])

    def test_rust_grouped_use_and_module_paths(self):
        repo = self.root / "rust"
        repo.mkdir()
        self.write_repo(repo, {
            "src/lib.rs": (
                "use crate::{alpha, beta::gamma};\n"
                "use crate::delta::{self, helper};\n"
                "pub mod alpha;\n"
                "pub mod beta;\n"
                "pub mod delta;\n"
                "pub fn run() {}\n"
            ),
            "src/alpha.rs": "pub fn a() {}\n",
            "src/beta/mod.rs": "pub mod gamma;\n",
            "src/beta/gamma.rs": "pub fn g() {}\n",
            "src/delta/mod.rs": "pub fn helper() {}\npub fn d() {}\n",
        })
        index = build_index(repo, cache=False)
        deps = set(index.dependencies("src/lib.rs"))
        self.assertIn("src/alpha.rs", deps)
        self.assertIn("src/beta/gamma.rs", deps)
        self.assertIn("src/delta/mod.rs", deps)

    def test_c_angle_include_and_function_after_include(self):
        repo = self.root / "c"
        repo.mkdir()
        self.write_repo(repo, {
            "main.c": '#include <util.h>\nint main(void) { return helper(); }\n',
            "util.h": "int helper(void);\n",
            "util.c": "int helper(void) { return 1; }\n",
        })
        index = build_index(repo, cache=False)
        self.assertIn("util.h", index.dependencies("main.c"))
        names = [s["name"] for s in index.file_symbols("main.c")]
        self.assertIn("main", names)

    def test_js_reexports_and_circular_imports(self):
        repo = self.root / "js"
        repo.mkdir()
        self.write_repo(repo, {
            "web/index.ts": 'export { greet } from "./app";\nexport * from "./util";\n',
            "web/app.ts": 'import { load } from "./util";\nexport function greet() { return load(); }\n',
            "web/util.ts": "export function load() { return 1; }\n",
            "cyc/a.py": "import cyc.b\n",
            "cyc/b.py": "import cyc.a\n",
            "cyc/__init__.py": "",
        })
        index = build_index(repo, cache=False)
        deps = index.dependencies("web/index.ts")
        self.assertIn("web/app.ts", deps)
        self.assertIn("web/util.ts", deps)
        self.assertIn("cyc/b.py", index.dependencies("cyc/a.py"))
        self.assertIn("cyc/a.py", index.dependencies("cyc/b.py"))
        self.assertIn("cyc/b.py", index.dependencies("cyc/a.py", depth=3))

    def test_ast_constant_matching_and_cross_language_fallback(self):
        repo = self.root / "ast"
        repo.mkdir()
        self.write_repo(repo, {
            "a.py": "def f():\n    return 1\n\ndef g():\n    return 2\n",
            "lib.rs": "pub fn run(x: i32) -> i32 { x + 1 }\n",
        })
        index = build_index(repo, cache=False)
        exact = ast_search(index, "return 1", "python")
        self.assertEqual(exact["count"], 1)
        self.assertEqual(exact["matches"][0]["symbol"], "f")
        wild = ast_search(index, "return $x", "python")
        self.assertEqual(wild["count"], 2)
        # A non-Python pattern without an explicit language must not fail the
        # whole search: Python parse fails, token languages still run.
        found = ast_search(index, "fn $name($*args) $*body")
        self.assertGreaterEqual(found["count"], 1)
        self.assertEqual(found["matches"][0]["path"], "lib.rs")
        with self.assertRaises(UsageError):
            ast_search(index, "x" * 5000)

    def test_dedupe_not_recorded_when_budget_drops_code(self):
        repo = self.root / "dedupe"
        repo.mkdir()
        self.write_repo(repo, {"pkg/core.py": (
            "def compute(value):\n"
            "    total = value * 2\n"
            + "".join(f"    total += {n}\n" for n in range(30)) +
            "    return total\n"
        )})
        index = build_index(repo, cache=False)
        retriever = get_retriever(repo, cache=False)[1]
        ledger = ContextLedger()
        tight = retriever.search("compute", detail="code", budget=64, limit=1, ledger=ledger)
        self.assertEqual(tight["data"]["metrics"]["deduplicated_items"], 0)
        self.assertEqual(ledger.snapshot()["deduped"], 0)
        full = retriever.search("compute", detail="code", budget=1200, limit=1, ledger=ledger)
        self.assertIn("return total", full["text"])
        self.assertNotIn("already sent", full["text"])

    def test_python_nested_callees_and_syntax_error_fallback(self):
        repo = self.root / "pyfallback"
        repo.mkdir()
        self.write_repo(repo, {
            "pkg/helpers.py": "def load():\n    return 1\n",
            "pkg/nested.py": (
                "def outer():\n"
                "    outer_call()\n"
                "    def inner():\n"
                "        inner_call()\n"
                "    inner()\n"
                "    return 1\n"
            ),
            "pkg/broken.py": (
                "from .helpers import load\n"
                "def usable():\n"
                "    return load()\n"
                "class Broken(:\n"
                "    def method(self):\n"
                "        pass\n"
            ),
        })
        index = build_index(repo, cache=False)
        refs = index.files["pkg/nested.py"]["refs"]
        outer_calls = {callee for caller, callee in refs if caller == "outer"}
        inner_calls = {callee for caller, callee in refs if caller == "outer.inner"}
        self.assertIn("outer_call", outer_calls)
        self.assertIn("inner", outer_calls)
        self.assertNotIn("inner_call", outer_calls)
        self.assertIn("inner_call", inner_calls)
        broken = index.files["pkg/broken.py"]
        self.assertIn("SyntaxError", broken["errors"])
        self.assertIn("usable", [s["name"] for s in broken["symbols"]])
        self.assertIn("Broken.method", [s["qualname"] for s in broken["symbols"]])
        self.assertIn("pkg/helpers.py", index.dependencies("pkg/broken.py"))

    def test_exact_symbol_ranking_and_generic_arrow_parser(self):
        repo = self.root / "ranking"
        repo.mkdir()
        self.write_repo(repo, {
            "src/helpers.py": "def url_for(endpoint):\n    return endpoint\n",
            "tests/test_url.py": "".join(
                f"def url_for_helper_{n}():\n    return {n}\n\n" for n in range(20)
            ),
            "web/compose.ts": (
                "export const compose = <C extends Context, E = Env>(\n"
                "  middleware: Function[],\n"
                "  onError?: ErrorHandler<E>\n"
                "): (context: C) => Promise<C> => {\n"
                "  return async (context: C) => context\n"
                "}\n"
            ),
        })
        index = build_index(repo, cache=False)
        retriever = get_retriever(repo, cache=False)[1]
        ranked = retriever.search("url_for", limit=5, detail="summary")
        self.assertEqual(ranked["data"]["results"][0]["path"], "src/helpers.py")
        matches = retriever.symbol("url_for", detail="signature")
        self.assertEqual(matches["data"]["matches"][0]["path"], "src/helpers.py")
        compose = index.find_symbols("compose", exact=True)
        self.assertEqual([s["path"] for s in compose], ["web/compose.ts"])
        self.assertEqual(compose[0]["kind"], "function")

    def test_retriever_invalidate_rebuilds_derived_indexes(self):
        repo = self.root / "invalidate"
        repo.mkdir()
        self.write_repo(repo, {"a.py": "def alpha():\n    return 1\n"})
        index = build_index(repo, cache=False)
        retriever = get_retriever(repo, cache=False)[1]
        from cloneparity.codesearch import retriever_for
        retriever = retriever_for(index)
        self.assertEqual(retriever.search("uniqueterm", detail="summary")["data"]["results"], [])
        index.texts["a.py"] = "def beta():\n    return uniqueterm\n"
        retriever.invalidate()
        found = retriever.search("uniqueterm", detail="summary")["data"]["results"]
        self.assertEqual(found[0]["path"], "a.py")

    def test_context_architecture_recent_cycles_session_and_full_code(self):
        repo = self.root / "contextmeta"
        repo.mkdir()
        self.write_repo(repo, {
            "a.py": "from .b import beta\n\ndef alpha():\n    return beta()\n# end-of-a\n",
            "b.py": "from .a import alpha\n\ndef beta():\n    return alpha()\n",
        })
        # A second commit plus uncommitted/untracked changes exercise recent Git metadata.
        (repo / "a.py").write_text(
            "from .b import beta\n\ndef alpha():\n    return beta()\n# end-of-a\n# second\n",
            encoding="utf-8")
        subprocess.check_call(["git", "add", "a.py"], cwd=repo)
        subprocess.check_call(["git", "commit", "-qm", "second"], cwd=repo,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        (repo / "b.py").write_text(
            "from .a import alpha\n\ndef beta():\n    return alpha()\n# dirty\n",
            encoding="utf-8")
        (repo / "untracked.py").write_text("def fresh():\n    return 1\n", encoding="utf-8")
        _, retriever = get_retriever(repo, cache=False)
        ledger = ContextLedger()
        with use_ledger(ledger):
            first = retriever.context("alpha beta", focus=["a.py"], budget=1600,
                                      detail="code", limit=1, ledger=ledger)
        data = first["data"]
        self.assertIn("architecture", data)
        cycle_sets = [set(group) for group in data["architecture"]["cycles"]]
        self.assertIn({"a.py", "b.py"}, cycle_sets)
        self.assertIn("# architecture:", first["text"])
        self.assertIn("# cycles", first["text"])
        recent = data["recent_changes"]
        self.assertGreaterEqual(len(recent["commits"]), 2)
        self.assertTrue(any(item["path"] == "b.py" for item in recent["dirty"]))
        self.assertTrue(any(item["path"] == "untracked.py" for item in recent["dirty"]))
        self.assertIn("# recent ", first["text"])
        self.assertIn("# uncommitted:", first["text"])
        deps = data["dependencies"]
        self.assertTrue(any(dep["path"] == "b.py" and "import" in dep["kinds"] for dep in deps))
        # Default symbol-bounded code excludes the trailing marker; full_code includes the file.
        self.assertNotIn("# end-of-a", first["text"])
        full = retriever.context("alpha beta", focus=["a.py"], budget=2000, detail="code",
                                 full_code=True, include_dependencies=False,
                                 include_architecture=False, include_recent=False, ledger=ledger)
        self.assertIn("# end-of-a", full["text"])
        self.assertIn("# second", full["text"])
        self.assertTrue(full["data"]["files"][0].get("full_code"))
        # The same ledger provides session continuity on the next call.
        second = retriever.context("alpha beta", focus=["a.py"], budget=1600, detail="map",
                                   ledger=ledger)
        self.assertGreaterEqual(second["data"]["session"]["calls"], 1)
        self.assertIn("# session:", second["text"])
        self.assertTrue(second["data"]["session"]["files"])

    def test_context_can_omit_optional_sections(self):
        repo = self.root / "contextminimal"
        repo.mkdir()
        self.write_repo(repo, {"a.py": "def alpha():\n    return 1\n"})
        _, retriever = get_retriever(repo, cache=False)
        result = retriever.context("alpha", budget=400, detail="map",
                                   include_architecture=False, include_recent=False)
        self.assertNotIn("architecture", result["data"])
        self.assertNotIn("recent_changes", result["data"])
        self.assertNotIn("# architecture:", result["text"])

    def test_mcp_session_ledgers_are_isolated_per_repository(self):
        content = "def compute(value):\n    total = value * 2\n    return total\n"
        repo1 = self.root / "one"
        repo2 = self.root / "two"
        repo1.mkdir()
        repo2.mkdir()
        self.write_repo(repo1, {"pkg/core.py": content})
        self.write_repo(repo2, {"pkg/core.py": content})
        out = io.StringIO()
        server = Server(out)
        args = {"query": "compute", "detail": "code", "budget": 1500}
        for request_id, repo in ((1, repo1), (2, repo1), (3, repo2)):
            server.handle({"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                           "params": {"name": "cloneparity_search",
                                      "arguments": {**args, "repo": str(repo)}}})
            server._workers[-1].join(timeout=10)
        replies = {json.loads(line)["id"]: json.loads(line) for line in out.getvalue().splitlines()}
        first = replies[1]["result"]["structuredContent"]
        second = replies[2]["result"]["structuredContent"]
        other = replies[3]["result"]["structuredContent"]
        self.assertEqual(first["metrics"]["deduplicated_items"], 0)
        self.assertGreaterEqual(second["metrics"]["deduplicated_items"], 1)
        self.assertEqual(other["metrics"]["deduplicated_items"], 0)
        self.assertNotIn("already sent", replies[3]["result"]["content"][0]["text"])

    def test_multiple_and_nested_type_scopes_across_languages(self):
        repo = self.root / "scopes"
        repo.mkdir()
        self.write_repo(repo, {
            "src/Multi.java": (
                "package demo;\n"
                "class A {\n"
                "  void first() {}\n"
                "  class Inner { void innerMethod() {} }\n"
                "  void second() {}\n"
                "}\n"
                "class B { void third() {} }\n"
            ),
            "web/multi.ts": (
                "export class One {\n"
                "  alpha() { return 1; }\n"
                "  class Nested { beta() { return 2; } }\n"
                "  gamma() { return 3; }\n"
                "}\n"
                "export class Two { delta() { return 4; } }\n"
            ),
            "native/multi.rs": (
                "pub struct A {}\n"
                "impl A { pub fn one(&self) {} }\n"
                "pub struct B {}\n"
                "impl B { pub fn two(&self) {} }\n"
            ),
        })
        index = build_index(repo, cache=False)
        java = {s["qualname"] for s in index.file_symbols("src/Multi.java")}
        self.assertIn("A.first", java)
        self.assertIn("A.Inner.innerMethod", java)
        self.assertIn("A.second", java)
        self.assertIn("B.third", java)
        ts = {s["qualname"] for s in index.file_symbols("web/multi.ts")}
        self.assertIn("One.alpha", ts)
        self.assertIn("One.Nested.beta", ts)
        self.assertIn("One.gamma", ts)
        self.assertIn("Two.delta", ts)
        rust = {s["qualname"] for s in index.file_symbols("native/multi.rs")}
        self.assertIn("A::one", rust)
        self.assertIn("B::two", rust)

    def test_context_ledgers_are_isolated_between_sessions(self):
        repo = self.root / "sessions"
        repo.mkdir()
        self.write_repo(repo, {"core.py": (
            "def compute(value):\n"
            "    total = value * 2\n"
            "    return total\n"
        )})
        _, retriever = get_retriever(repo, cache=False)
        session_a = ContextLedger()
        session_b = ContextLedger()
        first = retriever.search("compute", detail="code", budget=1000,
                                 limit=1, ledger=session_a)
        again_a = retriever.search("compute", detail="code", budget=1000,
                                   limit=1, ledger=session_a)
        fresh_b = retriever.search("compute", detail="code", budget=1000,
                                   limit=1, ledger=session_b)
        self.assertIn("return total", first["text"])
        self.assertGreaterEqual(again_a["data"]["metrics"]["deduplicated_items"], 1)
        self.assertEqual(fresh_b["data"]["metrics"]["deduplicated_items"], 0)
        self.assertIn("return total", fresh_b["text"])
        # The contextvar binding is honored by Retriever methods and restored
        # after each use_ledger block without touching other sessions.
        session_c = ContextLedger()
        before_b = session_b.snapshot()
        with use_ledger(session_a):
            bound_a = retriever.search("compute", detail="code", budget=1000, limit=1)
        self.assertGreaterEqual(bound_a["data"]["metrics"]["deduplicated_items"], 1)
        self.assertEqual(session_b.snapshot(), before_b)
        with use_ledger(session_c):
            bound_c = retriever.search("compute", detail="code", budget=1000, limit=1)
        self.assertEqual(bound_c["data"]["metrics"]["deduplicated_items"], 0)
        self.assertIn("return total", bound_c["text"])

    def test_incremental_cycle_and_architecture_coherence_after_rename_delete(self):
        repo = self.root / "cycleincr"
        repo.mkdir()
        self.write_repo(repo, {
            "a.py": "import b\n\ndef alpha():\n    return 1\n",
            "b.py": "import a\n\ndef beta():\n    return 2\n",
            "c.py": "import a\n\ndef gamma():\n    return 3\n",
        })
        first = build_index(repo, cache=True)
        self.assertTrue(any(set(group) == {"a.py", "b.py"} for group in first.cycles()))
        arch = first.architecture()
        self.assertTrue(any(set(group) == {"a.py", "b.py"} for group in arch["cycles"]))
        # Break the cycle by renaming b.py and pointing it at c.py instead.
        (repo / "b.py").rename(repo / "b_renamed.py")
        (repo / "b_renamed.py").write_text(
            "import c\n\ndef beta():\n    return 2\n", encoding="utf-8")
        second = build_index(repo, cache=True)
        self.assertEqual(second.cycles(), [])
        self.assertEqual(second.architecture()["cycles"], [])
        self.assertNotIn("b.py", second.files)
        self.assertIn("b_renamed.py", second.files)
        self.assertEqual(second.dependencies("b_renamed.py"), ["c.py"])
        self.assertEqual(second.dependencies("c.py"), ["a.py"])
        self.assertEqual(second.dependencies("a.py"), [])
        # Deleting a target removes reverse dependents as well.
        (repo / "a.py").unlink()
        third = build_index(repo, cache=True)
        self.assertEqual(third.dependents("a.py"), [])
        self.assertEqual(third.dependencies("c.py"), [])
        self.assertEqual(third.cycles(), [])

    def test_retrievers_and_caches_stay_isolated_between_projects(self):
        one = self.root / "proj_one"
        two = self.root / "proj_two"
        one.mkdir()
        two.mkdir()
        self.write_repo(one, {"only_one.py": "def uniqueprojectone():\n    return 1\n"})
        self.write_repo(two, {"only_two.py": "def uniqueprojecttwo():\n    return 2\n"})
        idx_one, ret_one = get_retriever(one, cache=True)
        idx_two, ret_two = get_retriever(two, cache=True)
        self.assertIsNot(idx_one, idx_two)
        self.assertIsNot(ret_one, ret_two)
        self.assertIn("only_one.py", idx_one.files)
        self.assertNotIn("only_two.py", idx_one.files)
        self.assertEqual(ret_one.search("uniqueprojectone")["data"]["results"][0]["path"], "only_one.py")
        self.assertEqual(ret_one.search("uniqueprojecttwo")["data"]["results"], [])
        self.assertEqual(ret_two.search("uniqueprojecttwo")["data"]["results"][0]["path"], "only_two.py")
        self.assertEqual(ret_two.search("uniqueprojectone")["data"]["results"], [])
        # Same cached root reuses objects while unchanged, then rebuilds on edit.
        idx_one_again, ret_one_again = get_retriever(one, cache=True)
        self.assertIs(idx_one, idx_one_again)
        self.assertIs(ret_one, ret_one_again)
        (one / "only_one.py").write_text(
            "def renamedprojectone():\n    return 3\n", encoding="utf-8")
        idx_one_new, ret_one_new = get_retriever(one, cache=True)
        self.assertIsNot(idx_one, idx_one_new)
        self.assertIsNot(ret_one, ret_one_new)
        self.assertEqual(ret_one_new.search("uniqueprojectone")["data"]["results"], [])
        self.assertEqual(ret_one_new.search("renamedprojectone")["data"]["results"][0]["path"], "only_one.py")

    def test_exact_symbol_bonus_not_double_counted_when_tokens_differ(self):
        repo = self.root / "exactbonus"
        repo.mkdir()
        self.write_repo(repo, {"mod.py": "def HTTPResponse():\n    return 1\n"})
        from cloneparity.codesearch import retriever_for
        index = build_index(repo, cache=False)
        retriever = retriever_for(index)
        # Lowercase query tokenizes differently from the camel-case name, so
        # the exact-name and exact-qualname paths both match the same symbol.
        scores, per_symbol = retriever._symbol_scores(["httpresponse"], "httpresponse")
        self.assertEqual(list(per_symbol.values()), [12.0])
        self.assertEqual(scores, {"mod.py": 12.0})
        hits = retriever.search("httpresponse", limit=3, detail="signature")["data"]["results"]
        self.assertEqual(hits[0]["path"], "mod.py")


if __name__ == "__main__":
    unittest.main()
