"""Command line front-end for the read-only code-understanding engine."""
from __future__ import annotations

import json

from .codesearch import (
    DEFAULT_BUDGET, DEFAULT_LIMIT, MAX_MAP_FILES, get_retriever,
)


def _common(p) -> None:
    p.add_argument("--repo", default=".", help="Git repository to index (default: .)")
    p.add_argument("--include", action="append", default=[], metavar="GLOB",
                   help="only index matching paths/prefixes (repeatable)")
    p.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                   help="never index matching paths (repeatable)")
    p.add_argument("--json", action="store_true", help="print structured JSON instead of text")


def add_parsers(sub) -> None:
    p = sub.add_parser("map", help="token-bounded repository map of files and symbols")
    _common(p)
    p.add_argument("query", nargs="?", help="optional query to focus the map")
    p.add_argument("--budget", type=int, default=DEFAULT_BUDGET, help="token budget (default 2000)")
    p.add_argument("--max-files", type=int, default=60, help=f"maximum files (1..{MAX_MAP_FILES})")
    p.add_argument("--max-symbols", type=int, default=8, help="symbols shown per file (default 8)")
    p.add_argument("--language", help="filter by language (python, typescript, rust, go, ...)")
    p.add_argument("--fusion", choices=["weighted", "rrf"], default="rrf")

    p = sub.add_parser("search", help="hybrid code search with bounded progressive results")
    _common(p)
    p.add_argument("query", nargs="+", help="natural-language or identifier query; supports lang:, kind:, path:")
    p.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="maximum results (default 10)")
    p.add_argument("--budget", type=int, default=DEFAULT_BUDGET, help="token budget (default 2000)")
    p.add_argument("--language")
    p.add_argument("--kind", help="symbol kind filter (function, class, method, ...)")
    p.add_argument("--path", help="path prefix filter")
    p.add_argument("--fusion", choices=["weighted", "rrf"], default="rrf")
    p.add_argument("--detail", choices=["summary", "signature", "snippet", "code"], default="summary")
    p.add_argument("--no-dedupe", action="store_true", help="disable repeated-block deduplication")

    p = sub.add_parser("symbol", help="locate a symbol definition with dependencies")
    _common(p)
    p.add_argument("name", help="exact symbol name (case-insensitive fallback)")
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--budget", type=int, default=DEFAULT_BUDGET)
    p.add_argument("--detail", choices=["signature", "code"], default="code")
    p.add_argument("--no-dependencies", action="store_true")
    p.add_argument("--no-dedupe", action="store_true")

    p = sub.add_parser("ast", help="structural AST/token pattern search with $metavariables")
    _common(p)
    p.add_argument("pattern", help="Python AST pattern or token pattern, e.g. 'return $x + $y'")
    p.add_argument("--language", help="restrict to one language")
    p.add_argument("--limit", type=int, default=20, help="maximum matches (default 20, max 200)")

    p = sub.add_parser("context", help="progressive task context with budget and deduplication")
    _common(p)
    p.add_argument("query", nargs="*", help="task description or question")
    p.add_argument("--focus", action="append", default=[], metavar="SYMBOL_OR_PATH",
                   help="pin a symbol or file in context (repeatable)")
    p.add_argument("--budget", type=int, default=DEFAULT_BUDGET)
    p.add_argument("--limit", type=int, default=8)
    p.add_argument("--detail", choices=["map", "snippets", "code", "auto"], default="auto")
    p.add_argument("--fusion", choices=["weighted", "rrf"], default="rrf")
    p.add_argument("--language")
    p.add_argument("--no-dependencies", action="store_true")
    p.add_argument("--no-dedupe", action="store_true")
    p.add_argument("--no-architecture", action="store_true", help="omit the repository architecture overview")
    p.add_argument("--no-recent", action="store_true", help="omit recent Git commits and uncommitted files")
    p.add_argument("--recent-commits", type=int, default=10, help="recent commits to inspect (1..50)")
    p.add_argument("--full-code", action="store_true",
                   help="with --detail code, include the whole file when it fits the budget")


def _emit(result: dict, as_json: bool) -> int:
    if as_json:
        print(json.dumps(result["data"], indent=2, ensure_ascii=True))
    else:
        print(result["text"])
    return 0


def run(args) -> int:
    includes = getattr(args, "include", []) or []
    excludes = getattr(args, "exclude", []) or []
    _, retriever = get_retriever(args.repo, includes=includes, excludes=excludes)
    action = args.action
    if action == "map":
        result = retriever.repo_map(
            getattr(args, "query", None), budget=args.budget, max_files=args.max_files,
            max_symbols=args.max_symbols, fusion=args.fusion, language=args.language)
        return _emit(result, args.json)
    if action == "search":
        result = retriever.search(
            " ".join(args.query), limit=args.limit, budget=args.budget,
            language=args.language, kind=args.kind, path_prefix=args.path,
            fusion=args.fusion, detail=args.detail, dedupe=not args.no_dedupe)
        return _emit(result, args.json)
    if action == "symbol":
        result = retriever.symbol(
            args.name, budget=args.budget, limit=args.limit, detail=args.detail,
            include_dependencies=not args.no_dependencies, dedupe=not args.no_dedupe)
        return _emit(result, args.json)
    if action == "ast":
        from .astquery import ast_search
        found = ast_search(retriever.index, args.pattern, language=args.language, limit=args.limit)
        if args.json:
            print(json.dumps(found, indent=2, ensure_ascii=True))
            return 0
        lines = [f"# ast: {args.pattern} ({found['count']} match(es), engine={found['engine']})"]
        for match in found["matches"]:
            where = match["symbol"] or match["kind"] or "-"
            lines.append(f"{match['path']}:{match['line']}-{match['end_line']} {where}")
            snippet = match.get("snippet") or ""
            if snippet:
                lines.append(snippet)
        print("\n".join(lines))
        return 0
    if action == "context":
        result = retriever.context(
            " ".join(args.query), budget=args.budget, focus=args.focus,
            include_dependencies=not args.no_dependencies, detail=args.detail,
            fusion=args.fusion, limit=args.limit, dedupe=not args.no_dedupe,
            language=args.language, include_architecture=not args.no_architecture,
            include_recent=not args.no_recent, recent_commits=args.recent_commits,
            full_code=args.full_code)
        return _emit(result, args.json)
    raise ValueError(f"unknown code command: {action}")
