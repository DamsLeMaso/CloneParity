"""Model Context Protocol server (JSON-RPC 2.0 over stdio), no dependency.

Newline-delimited UTF-8 JSON on stdin/stdout, as the MCP stdio transport
specifies; diagnostics go to stderr only. Tool calls run in worker threads,
so `ping` and `notifications/cancelled` are answered while an analysis
runs. A cancelled call, or the client closing stdin, stops the command's
process tree and removes the work directory. When the client sends a
progress token, every experiment is reported with `notifications/progress`.
"""

from __future__ import annotations

import contextvars
import json
import math
import sys
import threading
import traceback

from . import __version__
from .engine import Analyzer, Options, UsageError
from .gitutil import GitError
from .report import clean_text, to_dict, to_markdown, to_text

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

_COMMON = {
    "repo": {"type": "string", "description": "Absolute filesystem path on the MCP server host to an existing Git repository with at least one commit, or to a directory inside it. Not a GitHub URL. The tool resolves the repository root."},
    "exclude": {"type": "array", "items": {"type": "string"}, "default": [],
                "description": "Additional glob patterns for local paths to omit from candidate discovery, e.g. ['node_modules', 'build/**']. Default: no additional exclusions; built-in exclusions still apply."},
    "env": {"type": "array", "items": {"type": "string"}, "default": [],
            "description": "Names (not values) of existing environment variables to consider as local-state candidates, e.g. ['API_URL']. Missing variables are ignored; values are not returned as candidates."},
    "isolate_env": {"type": "boolean", "default": False,
                    "description": "If true, treat variables outside a minimal base environment as candidates. For check/verify, test commands start with the base environment and selected candidates. For list, only enumerate these names. If false, inherit other host variables."},
}
_RUN = {
    **_COMMON,
    "command": {"type": "string", "description": "Trusted shell command executed in a temporary checkout at the repository root, e.g. 'python -m pytest -q' or 'npm test'. Exit code 0 means pass. Do not supply an untrusted command: it has the host user's permissions and may access the network or other paths."},
    "setup": {"type": "string", "description": "Optional trusted shell command run before the test/build command in each experiment, e.g. 'npm ci'. A nonzero setup exit fails the experiment. Omit when no setup is needed."},
    "siblings": {"type": "array", "items": {"type": "string"}, "default": [],
                 "description": "Neighboring Git repositories needed by the command at ../NAME. Each entry is 'NAME' or 'NAME=PATH', with PATH relative to the source repository's parent. Each neighbor is restored from committed HEAD, not its local changes."},
    "timeout": {"type": "number", "default": 600,
                "description": "Positive, finite timeout in seconds for each setup or command run (default 600). Not a total analysis deadline; a check can run many experiments."},
    "layout": {"type": "string", "enum": ["clone", "worktree"], "default": "clone",
               "description": "Temporary checkout type: 'clone' (default) or 'worktree' linked to CloneParity's private repository copy, not the source repository."},
    "format": {"type": "string", "enum": ["summary", "markdown", "json"], "default": "summary",
               "description": "Response format: 'summary' returns concise text plus compact structuredContent; 'markdown' returns a detailed report plus compact structuredContent; 'json' returns full structuredContent and JSON text, including experiments. Reports can include redacted command output; review before sharing."},
}
_RUNS_COMMANDS = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True}

TOOLS = [
    {
        "name": "cloneparity_verify",
        "title": "Verify a fresh Git checkout",
        "description": (
            "Quickly test whether a trusted build or test command passes from committed HEAD without local-only state. "
            "Use as a pre-PR or CI parity gate when you need a yes/no answer, not a diagnosis. Runs a fresh checkout "
            "once; if it fails, tests with available local state restored when candidates exist. Returns text and "
            "structuredContent including status, exit_code, message and experiment count. 'parity' means the fresh "
            "checkout passed; 'broken' means restoring local state made it pass; 'baseline_failed' means the available "
            "local state did not make it pass. An incomplete analysis can be 'inconclusive'. This does not isolate the "
            "responsible files or detect pollution when the fresh checkout passes: use cloneparity_check for diagnosis, "
            "or cloneparity_list for an inventory without executing anything. Requires a local Git repository and trusted "
            "shell command. Does not commit changes or run the command in the source checkout. Temporary checkouts are "
            "not a security sandbox: commands can affect the host or network. Secret-looking files may be withheld."),
        "inputSchema": {"type": "object", "properties": _RUN, "required": ["repo", "command"]},
        "annotations": _RUNS_COMMANDS,
    },
    {
        "name": "cloneparity_check",
        "title": "Diagnose missing or breaking local Git state",
        "description": (
            "Find which local-only files, uncommitted changes or selected environment variables cause a build or test "
            "to pass or fail differently from a fresh checkout of HEAD. Use when CI or an agent's worktree fails but "
            "your local tree passes, when stale local state breaks a working clean clone, or when both problems coexist. "
            "Unlike cloneparity_verify (a fast gate), this runs multiple controlled experiments and attempts to reduce "
            "and confirm the causes. Unlike cloneparity_list, it executes commands and tests whether candidates matter. "
            "Returns text and structuredContent with status, exit_code, message, confirmed when available, causes and "
            "suggested fixes when found, warnings and experiment count. Causes with effect 'breaks' identify harmful "
            "local items; other causes identify required items. A confirmed set is 1-minimal, not necessarily the globally "
            "smallest set. Fixes are suggestions only, not applied. Status can be 'parity', 'broken', 'baseline_failed' "
            "or 'inconclusive'; a baseline_failed result may contain a verified breaking or mixed set. Treat unconfirmed "
            "or inconclusive findings as hypotheses, not proof. Requires a local Git repository and trusted shell command. "
            "Each experiment can run setup and the command, so increase the client's overall tool timeout for slow tests. "
            "Secret-looking files may be withheld, and external dependencies or flaky tests can prevent diagnosis. "
            "Runs in temporary checkouts, not the source checkout, but is not a security sandbox: commands can affect "
            "the host or network."),
        "inputSchema": {"type": "object", "properties": {
            **_RUN, "max_experiments": {"type": "integer", "default": 60,
                                         "description": "Maximum experiment budget for the diagnostic search (default 60). A smaller budget reduces work but can leave the result inconclusive or unconfirmed; increase for larger candidate sets."}},
            "required": ["repo", "command"]},
        "annotations": _RUNS_COMMANDS,
    },
    {
        "name": "cloneparity_list",
        "title": "Inventory local-only Git state without running tests",
        "description": (
            "List candidate local state absent from a checkout of HEAD: ignored and untracked paths, modified and "
            "deleted tracked paths, and optionally environment variable names. Use before running a diagnostic to see "
            "what could differ, or when you only need an inventory and must not execute a shell command. Does not run "
            "a build or test, restore files, or prove that candidates are required. Unlike cloneparity_verify, it does "
            "not test whether a fresh checkout passes; unlike cloneparity_check, it does not identify causal dependencies. "
            "Requires only a local Git repository with a commit. Returns human-readable text plus structuredContent "
            "with candidates (kind/path pairs), withheld (path-to-reason mapping for secret-looking files), excluded "
            "(paths) and skipped (path-to-reason mapping). Environment candidates are names only. The command field "
            "is not needed. An empty inventory does not rule out external dependencies."),
        "inputSchema": {"type": "object", "properties": _COMMON, "required": ["repo"]},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
]
TOOLS.append({
    "name": "cloneparity_assurance_plan",
    "title": "Plan reviewed snapshot assurance without running tests",
    "description": ("Read a user-reviewed external JSON dependency policy and inspect a local Git working "
                    "snapshot. Return exact policy and snapshot hashes, affected components, protected edits "
                    "and conservative full-test fallback reasons. Does not execute any test or provide a "
                    "pass verdict. Do not treat this plan or a partial test as complete acceptance."),
    "inputSchema": {"type": "object", "properties": {
        "repo": {"type": "string", "description": "Local Git repository path"},
        "policy": {"type": "string", "description": "Explicit reviewed external JSON policy path"}
    }, "required": ["repo", "policy"], "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "openWorldHint": False}
})
TOOLS.append({
    "name": "cloneparity_infer",
    "title": "Discover advisory Python, .NET, TypeScript or Rust dependency impact",
    "description": ("Read tracked and non-ignored working files without importing or executing code. "
                    "Infer Python imports or .NET, TypeScript and Cargo manifest edges and report "
                    "reverse-transitive impact, ambiguous and unknown inputs. Set graph=true to also "
                    "return the bounded static adjacency list (dependencies). Advisory only; "
                    "never skip full validation based on this graph."),
    "inputSchema": {"type": "object", "properties": {
        "repo": {"type": "string"},
        "language": {"type": "string", "enum": ["python", "dotnet", "typescript", "rust"]},
        "source_roots": {"type": "array", "items": {"type": "string"}},
        "graph": {"type": "boolean", "default": False,
                  "description": "Include the static adjacency list (dependencies) in structuredContent."}
    }, "required": ["repo", "language"], "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "openWorldHint": False}
})
TOOLS.append({
    "name": "cloneparity_prove",
    "title": "Plan or verify an exact working snapshot",
    "description": ("Plan by default: capture working changes and return a command/snapshot contract SHA-256. "
                    "Execution requires execute=true and the exact reviewed contract hash from the plan. "
                    "Uses independent private checkouts; optional comparison with unchanged HEAD. "
                    "A result describes only the trusted command and captured working snapshot. "
                    "Not an OS sandbox; trusted commands can access the host. Cancellation stops running "
                    "test processes cooperatively; Git preparation is not interruptible by this adapter."),
    "inputSchema": {"type": "object", "properties": {
        "repo": {"type": "string"},
        "argv": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "setup": {"type": "string"},
        "timeout": {"type": "number", "default": 600},
        "repeat": {"type": "integer", "minimum": 1, "maximum": 3, "default": 1},
        "against_head": {"type": "boolean", "default": False},
        "isolate_env": {"type": "boolean", "default": False},
        "execute": {"type": "boolean", "default": False},
        "expect_contract": {"type": "string"}
    }, "required": ["repo", "argv"], "additionalProperties": False},
    "annotations": _RUNS_COMMANDS,
})
TOOLS.append({
    "name": "cloneparity_coverage_plan",
    "title": "Prioritize tests from reviewed baseline coverage",
    "description": ("Read pinned external pytest coverage and test inventory, compare exact committed "
                    "candidate against independently reviewed policy base, and return a bounded list "
                    "of priority test IDs and uncertainty reasons. No execution or acceptance. Full "
                    "validation remains required; never omit tests based on this plan."),
    "inputSchema": {"type": "object", "properties": {
        **{name: {"type": "string"} for name in
           ("repo", "candidate", "policy", "expect_policy", "coverage", "manifest", "expect_manifest")},
        "max_tests": {"type": "integer", "minimum": 1, "maximum": 512, "default": 128}
    }, "required": ["repo", "candidate", "policy", "expect_policy", "coverage", "manifest", "expect_manifest"],
        "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "openWorldHint": False}
})
_CODE_COMMON = {
    "repo": {"type": "string", "description": "Local Git repository path."},
    "include": {"type": "array", "items": {"type": "string"}, "default": [],
                "description": "Only index matching paths or path prefixes."},
    "exclude": {"type": "array", "items": {"type": "string"}, "default": [],
                "description": "Skip matching paths (on top of built-in cache/vendor exclusions)."},
}
_CODE_READ = {"readOnlyHint": True, "openWorldHint": False}
TOOLS.extend([
    {
        "name": "cloneparity_map",
        "title": "Token-bounded repository symbol map",
        "description": ("Read tracked and non-ignored files without importing or executing code and return a "
                        "bounded map of files and symbols. Optionally rank files by a query. Token estimates "
                        "use ceil(chars/4). Read-only; results are advisory navigation, not proof."),
        "inputSchema": {"type": "object", "properties": {
            **_CODE_COMMON,
            "query": {"type": "string", "description": "Optional focus query."},
            "budget": {"type": "integer", "minimum": 64, "maximum": 200000, "default": 2000},
            "max_files": {"type": "integer", "minimum": 1, "maximum": 2000, "default": 60},
            "max_symbols": {"type": "integer", "minimum": 1, "maximum": 100, "default": 8},
            "language": {"type": "string"},
            "fusion": {"type": "string", "enum": ["weighted", "rrf"], "default": "rrf"}
        }, "required": ["repo"], "additionalProperties": False},
        "annotations": _CODE_READ,
    },
    {
        "name": "cloneparity_search",
        "title": "Hybrid code search with progressive detail",
        "description": ("Search a local Git repository with BM25, symbol, path and dependency signals fused "
                        "into a ranked list. Supports lang:, kind: and path: filters and progressive detail "
                        "(summary, signature, snippet, code). Output is bounded by a token budget "
                        "(ceil(chars/4)) and repeated code blocks can be deduplicated across a session. "
                        "Read-only; code is never imported or executed."),
        "inputSchema": {"type": "object", "properties": {
            **_CODE_COMMON,
            "query": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 10},
            "budget": {"type": "integer", "minimum": 64, "maximum": 200000, "default": 2000},
            "language": {"type": "string"},
            "kind": {"type": "string"},
            "path": {"type": "string"},
            "fusion": {"type": "string", "enum": ["weighted", "rrf"], "default": "rrf"},
            "detail": {"type": "string", "enum": ["summary", "signature", "snippet", "code"], "default": "summary"},
            "dedupe": {"type": "boolean", "default": True}
        }, "required": ["repo", "query"], "additionalProperties": False},
        "annotations": _CODE_READ,
    },
    {
        "name": "cloneparity_symbol",
        "title": "Find a symbol definition and its dependencies",
        "description": ("Locate an exact symbol (case-insensitive fallback, suggestions when absent) and return "
                        "its bounded definition plus dependency signatures. Read-only; never executes code."),
        "inputSchema": {"type": "object", "properties": {
            **_CODE_COMMON,
            "name": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 5},
            "budget": {"type": "integer", "minimum": 64, "maximum": 200000, "default": 2000},
            "detail": {"type": "string", "enum": ["signature", "code"], "default": "code"},
            "include_dependencies": {"type": "boolean", "default": True},
            "dedupe": {"type": "boolean", "default": True}
        }, "required": ["repo", "name"], "additionalProperties": False},
        "annotations": _CODE_READ,
    },
    {
        "name": "cloneparity_ast",
        "title": "Structural AST or token pattern search",
        "description": ("Search Python structurally with the standard ast module or other supported languages "
                        "with a bounded token-pattern matcher. $name captures a node/token/balanced group and "
                        "$*name captures a span; repeated names must agree. Read-only."),
        "inputSchema": {"type": "object", "properties": {
            **_CODE_COMMON,
            "pattern": {"type": "string"},
            "language": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 20}
        }, "required": ["repo", "pattern"], "additionalProperties": False},
        "annotations": _CODE_READ,
    },
    {
        "name": "cloneparity_context",
        "title": "Progressive task context under a token budget",
        "description": ("Assemble focused task context: ranked files and symbols, optional snippets or code, "
                        "and dependency signatures, bounded by a token budget. Repeated code blocks are "
                        "deduplicated across calls in the same MCP session. Read-only."),
        "inputSchema": {"type": "object", "properties": {
            **_CODE_COMMON,
            "query": {"type": "string"},
            "focus": {"type": "array", "items": {"type": "string"}, "default": []},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 8},
            "budget": {"type": "integer", "minimum": 64, "maximum": 200000, "default": 2000},
            "detail": {"type": "string", "enum": ["map", "snippets", "code", "auto"], "default": "auto"},
            "fusion": {"type": "string", "enum": ["weighted", "rrf"], "default": "rrf"},
            "language": {"type": "string"},
            "include_dependencies": {"type": "boolean", "default": True},
            "include_architecture": {"type": "boolean", "default": True},
            "include_recent": {"type": "boolean", "default": True},
            "recent_commits": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
            "full_code": {"type": "boolean", "default": False},
            "dedupe": {"type": "boolean", "default": True}
        }, "required": ["repo"], "additionalProperties": False},
        "annotations": _CODE_READ,
    },
])
_TOOL_NAMES = {t["name"] for t in TOOLS}
_CODE_TOOLS = {"cloneparity_map", "cloneparity_search", "cloneparity_symbol",
               "cloneparity_ast", "cloneparity_context"}


class InvalidParams(ValueError):
    pass


def _get(args: dict, name: str, kind, default=None):
    value = args.get(name, default)
    if value is None:
        return default
    if kind is float and isinstance(value, int) and not isinstance(value, bool):
        value = float(value)
    if kind is list:
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise InvalidParams(f"'{name}' must be an array of strings")
        return value
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise InvalidParams(f"'{name}' must be of type {kind.__name__}")
    return value


def _timeout(value: float) -> float:
    if not math.isfinite(value) or value <= 0:
        raise InvalidParams("'timeout' must be a positive number of seconds")
    return value


def _options(args: dict, command: str = "", log=None, cancel=None, diagnose: bool = True) -> Options:
    layout = _get(args, "layout", str, "clone")
    if layout not in ("clone", "worktree"):
        raise InvalidParams("'layout' must be 'clone' or 'worktree'")
    return Options(
        command=command, setup=_get(args, "setup", str) or None,
        timeout=_timeout(_get(args, "timeout", float, 600.0)), max_experiments=_get(args, "max_experiments", int, 60),
        excludes=_get(args, "exclude", list, []), env_names=_get(args, "env", list, []),
        isolate_env=_get(args, "isolate_env", bool, False), layout=layout,
        siblings=_get(args, "siblings", list, []),
        log=log, cancel=cancel, diagnose=diagnose,
    )


def _compact(result) -> dict:
    d = to_dict(result, include_output=False)
    keep = ("status", "exit_code", "message", "confirmed", "causes", "suspects", "fixes", "alternative", "absolute_paths",
            "warnings", "repo", "commit", "duration", "version")
    out = {k: d[k] for k in keep if d.get(k) not in (None, [], {}, "")}
    out["experiments"] = len(d["experiments"])
    return out


def _call_code_tool(name: str, repo: str, args: dict) -> dict:
    from .codesearch import current_ledger, get_retriever
    includes = _get(args, "include", list, [])
    excludes = _get(args, "exclude", list, [])
    _, retriever = get_retriever(repo, includes=includes, excludes=excludes)
    ledger = current_ledger()
    if name == "cloneparity_map":
        result = retriever.repo_map(
            _get(args, "query", str), budget=_get(args, "budget", int, 2000),
            max_files=_get(args, "max_files", int, 60),
            max_symbols=_get(args, "max_symbols", int, 8),
            fusion=_get(args, "fusion", str, "rrf"),
            language=_get(args, "language", str), ledger=ledger)
        text, data = result["text"], result["data"]
    elif name == "cloneparity_search":
        query = _get(args, "query", str)
        if not query or not query.strip():
            raise InvalidParams("'query' is required")
        result = retriever.search(
            query, limit=_get(args, "limit", int, 10), budget=_get(args, "budget", int, 2000),
            language=_get(args, "language", str), kind=_get(args, "kind", str),
            path_prefix=_get(args, "path", str), fusion=_get(args, "fusion", str, "rrf"),
            detail=_get(args, "detail", str, "summary"), dedupe=_get(args, "dedupe", bool, True),
            ledger=ledger)
        text, data = result["text"], result["data"]
    elif name == "cloneparity_symbol":
        symbol = _get(args, "name", str)
        if not symbol or not symbol.strip():
            raise InvalidParams("'name' is required")
        result = retriever.symbol(
            symbol, budget=_get(args, "budget", int, 2000), limit=_get(args, "limit", int, 5),
            detail=_get(args, "detail", str, "code"),
            include_dependencies=_get(args, "include_dependencies", bool, True),
            dedupe=_get(args, "dedupe", bool, True), ledger=ledger)
        text, data = result["text"], result["data"]
    elif name == "cloneparity_ast":
        from .astquery import ast_search
        pattern = _get(args, "pattern", str)
        if not pattern or not pattern.strip():
            raise InvalidParams("'pattern' is required")
        data = ast_search(retriever.index, pattern, language=_get(args, "language", str),
                          limit=_get(args, "limit", int, 20))
        lines = [f"# ast: {pattern} ({data['count']} match(es), engine={data['engine']})"]
        for match in data["matches"]:
            where = match["symbol"] or match["kind"] or "-"
            lines.append(f"{match['path']}:{match['line']}-{match['end_line']} {where}")
            if match.get("snippet"):
                lines.append(match["snippet"])
        text = "\n".join(lines)
    else:  # cloneparity_context
        query = _get(args, "query", str) or ""
        focus = _get(args, "focus", list, [])
        if not query.strip() and not focus:
            raise InvalidParams("'query' or 'focus' is required")
        result = retriever.context(
            query, budget=_get(args, "budget", int, 2000), focus=focus,
            include_dependencies=_get(args, "include_dependencies", bool, True),
            detail=_get(args, "detail", str, "auto"), fusion=_get(args, "fusion", str, "rrf"),
            limit=_get(args, "limit", int, 8), dedupe=_get(args, "dedupe", bool, True),
            ledger=ledger, language=_get(args, "language", str),
            include_architecture=_get(args, "include_architecture", bool, True),
            include_recent=_get(args, "include_recent", bool, True),
            recent_commits=_get(args, "recent_commits", int, 10),
            full_code=_get(args, "full_code", bool, False))
        text, data = result["text"], result["data"]
    return {"content": [{"type": "text", "text": text}],
            "structuredContent": data, "isError": False}


def call_tool(name: str, args: dict, log=None, cancel=None) -> dict:
    if not isinstance(args, dict):
        raise InvalidParams("'arguments' must be an object")
    repo = args.get("repo")
    if not isinstance(repo, str) or not repo:
        raise InvalidParams("'repo' is required")
    if name in _CODE_TOOLS:
        return _call_code_tool(name, repo, args)
    if name == "cloneparity_coverage_plan":
        from types import SimpleNamespace
        from .test_impact import inspect
        fields = ("repo", "candidate", "policy", "expect_policy", "coverage", "manifest", "expect_manifest")
        if args.keys() - set(fields) - {"max_tests"}:
            raise InvalidParams("unknown coverage plan argument")
        values = {key: _get(args, key, str) for key in fields}
        if not all(values.values()):
            raise InvalidParams("all reviewed coverage inputs are required")
        data = inspect(SimpleNamespace(**values, max_tests=_get(args, "max_tests", int, 128)), cancel=cancel)
        # Keep the prose compact; structured content retains exact bounded IDs.
        return {"content": [{"type": "text", "text": "Observed tests: " + str(data["observed_test_count"]) +
                 "; full validation required. See structuredContent for priority IDs and limitations."}],
                "structuredContent": data, "isError": False}
    if name == "cloneparity_prove":
        from .mcp_proof import call_proof
        return call_proof(repo, args, log, cancel)
    if name == "cloneparity_infer":
        from .infer_workflow import infer
        from .workflow import _redact
        data = _redact(infer(repo, _get(args, "language", str),
                             _get(args, "source_roots", list, []),
                             _get(args, "graph", bool, False), cancel=cancel))
        return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=True)}],
                "structuredContent": data, "isError": False}
    if name == "cloneparity_assurance_plan":
        policy = _get(args, "policy", str)
        if not policy:
            raise InvalidParams("'policy' is required")
        from .assurance import preview
        from .workflow import _redact
        data = _redact(preview(repo, policy))
        return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=True)}],
                "structuredContent": data, "isError": False}
    if name == "cloneparity_list":
        found = Analyzer(repo, _options(args)).discover()
        data = {"candidates": [{"kind": c.kind, "path": c.path} for c in found.candidates],
                "withheld": found.withheld, "excluded": found.excluded, "skipped": found.skipped}
        lines = [f"{c['kind']}: {c['path']}" for c in data["candidates"]]
        lines += [f"withheld: {k} ({v})" for k, v in found.withheld.items()]
        text = "\n".join(lines) or "No local-only state: a fresh clone has everything this working tree has."
        return {"content": [{"type": "text", "text": text}], "structuredContent": data, "isError": False}
    command = args.get("command")
    if not isinstance(command, str) or not command.strip():
        raise InvalidParams("'command' is required")
    fmt = _get(args, "format", str, "summary")
    if fmt not in ("summary", "markdown", "json"):
        raise InvalidParams("'format' must be 'summary', 'markdown' or 'json'")
    opts = _options(args, command, log, cancel, diagnose=name == "cloneparity_check")
    result = Analyzer(repo, opts).analyze()
    if fmt == "json":
        data = to_dict(result)
        text = json.dumps(data, indent=1)
    else:
        data = _compact(result)
        text = to_markdown(result) if fmt == "markdown" else to_text(result)
    return {"content": [{"type": "text", "text": text}], "structuredContent": data, "isError": False}


class Server:
    def __init__(self, stdout):
        self._out = stdout
        self._binary = hasattr(stdout, "buffer")
        self._lock = threading.Lock()
        self._active: dict = {}  # request id (as JSON) -> threading.Event
        self._workers: list[threading.Thread] = []
        from .codesearch import ContextLedger
        self._ledger = ContextLedger()
        # One dedupe ledger per repository root so identical files in two
        # different projects opened in the same MCP session stay isolated.
        self._ledgers: dict[str, ContextLedger] = {}
        self._ContextLedger = ContextLedger

    def _ledger_for(self, repo) -> object:
        if not isinstance(repo, str) or not repo:
            return self._ledger
        try:
            from .gitutil import repo_root
            key = str(repo_root(repo))
        except Exception:
            import os
            key = os.path.abspath(repo)
        with self._lock:
            ledger = self._ledgers.get(key)
            if ledger is None:
                if len(self._ledgers) >= 32:
                    self._ledgers.clear()
                ledger = self._ContextLedger()
                self._ledgers[key] = ledger
            return ledger

    def send(self, message: dict) -> None:
        line = json.dumps(message) + "\n"  # ASCII-only: safe whatever the console code page
        with self._lock:
            if self._binary:
                self._out.buffer.write(line.encode("ascii"))
                self._out.buffer.flush()
            else:
                self._out.write(line)
                self._out.flush()

    def _reply(self, mid, result=None, error=None) -> None:
        msg = {"jsonrpc": "2.0", "id": mid}
        if error is not None:
            msg["error"] = error
        else:
            msg["result"] = result
        self.send(msg)

    def handle(self, message) -> None:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            self._reply(None, error={"code": -32600, "message": "invalid request"})
            return
        method = message.get("method")
        mid = message.get("id")
        if not isinstance(method, str):
            return  # a response to a request we never sent, or noise
        params = message.get("params") if "params" in message else {}
        if not isinstance(params, dict):
            if mid is not None:
                self._reply(mid, error={"code": -32602, "message": "params must be an object"})
            return
        if mid is None:  # notification
            if method == "notifications/cancelled":
                event = self._active.get(json.dumps(params.get("requestId")))
                if event is not None:
                    event.set()
            return
        if method == "initialize":
            requested = params.get("protocolVersion")
            version = requested if requested in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
            self._reply(mid, {
                "protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "cloneparity", "title": "CloneParity", "version": __version__},
                "instructions": ("Before saying a change works, call cloneparity_verify (fast) on the repository "
                                 "with the build or test command; if it reports broken, call cloneparity_check to "
                                 "find the exact uncommitted files or variables the command depends on.")})
        elif method == "ping":
            self._reply(mid, {})
        elif method == "tools/list":
            self._reply(mid, {"tools": TOOLS})
        elif method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str) or name not in _TOOL_NAMES:
                self._reply(mid, error={"code": -32602, "message": f"unknown tool: {name}"})
                return
            event = threading.Event()
            self._active[json.dumps(mid)] = event
            from .codesearch import bind_ledger
            args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            ctx = contextvars.copy_context()
            ctx.run(bind_ledger, self._ledger_for(args.get("repo")))
            worker = threading.Thread(target=ctx.run,
                                      args=(self._call, mid, name, params, event), daemon=True)
            self._workers.append(worker)
            worker.start()
        else:
            self._reply(mid, error={"code": -32601, "message": f"method not found: {method}"})

    def _call(self, mid, name: str, params: dict, event: threading.Event) -> None:
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        token = meta.get("progressToken")
        count = [0]

        def progress(line: str) -> None:
            count[0] += 1
            self.send({"jsonrpc": "2.0", "method": "notifications/progress",
                       "params": {"progressToken": token, "progress": count[0], "message": clean_text(line)[:200]}})
        try:
            result = call_tool(name, params.get("arguments") or {}, log=progress if token is not None else None,
                               cancel=event)
            if not event.is_set():  # no response to a cancelled request
                self._reply(mid, result)
        except KeyboardInterrupt:
            if not event.is_set():
                self._reply(mid, {"content": [{"type": "text", "text": "verification interrupted"}],
                                  "isError": True})
        except (GitError, UsageError, ValueError, OSError) as exc:
            if not event.is_set():
                self._reply(mid, {"content": [{"type": "text", "text": f"cloneparity error: {clean_text(str(exc))}"}],
                                  "isError": True})
        except Exception as exc:  # keep the server alive
            traceback.print_exc(file=sys.stderr)
            if not event.is_set():
                self._reply(mid, error={"code": -32603, "message": f"internal error: {clean_text(str(exc))}"})
        finally:
            self._active.pop(json.dumps(mid), None)

    def shutdown(self, wait: float = 60.0) -> None:
        """The client is gone: stop every running analysis and let it clean up."""
        for event in list(self._active.values()):
            event.set()
        for worker in self._workers:
            worker.join(timeout=wait)


def _lines(stdin):
    source = getattr(stdin, "buffer", stdin)
    for raw in source:
        yield raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw


def serve(stdin=None, stdout=None) -> int:
    server = Server(stdout or sys.stdout)
    try:
        for line in _lines(stdin or sys.stdin):
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except (ValueError, RecursionError):  # RecursionError: absurdly nested JSON
                server.send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
                continue
            try:
                server.handle(message)
            except Exception as exc:  # keep the server alive
                traceback.print_exc(file=sys.stderr)
                mid = message.get("id") if isinstance(message, dict) else None
                server.send({"jsonrpc": "2.0", "id": mid,
                             "error": {"code": -32603, "message": f"internal error: {clean_text(str(exc))}"}})
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
    return 0
