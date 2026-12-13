"""Minimal Model Context Protocol server (JSON-RPC 2.0 over stdio).

No dependency: newline-delimited JSON messages on stdin/stdout, as the MCP
stdio transport specifies. Diagnostics go to stderr only.
"""

from __future__ import annotations

import json
import sys
import traceback

from . import __version__
from .engine import Analyzer, Options, UsageError
from .gitutil import GitError
from .report import to_dict, to_markdown

SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

_COMMON = {
    "repo": {"type": "string", "description": "Absolute path of the git repository to analyze."},
    "exclude": {"type": "array", "items": {"type": "string"}, "description": "Glob patterns to ignore."},
    "env": {"type": "array", "items": {"type": "string"},
            "description": "Environment variable names to test as possible local dependencies."},
    "isolate_env": {"type": "boolean", "description": "Run with a minimal environment; other variables become candidates."},
}

TOOLS = [
    {
        "name": "cloneparity_check",
        "title": "Check fresh-clone parity",
        "description": (
            "Run a build or test command in fresh checkouts of HEAD (never in the repository itself) and find the "
            "minimal set of local, uncommitted items (git-ignored files, untracked files, local edits, environment "
            "variables) the command needs to pass. Returns a Markdown report with suggested fixes and the JSON "
            "result. Status: parity, broken, inconclusive or baseline_failed. Can take several minutes: each "
            "experiment runs the command once."),
        "inputSchema": {
            "type": "object",
            "properties": {
                **_COMMON,
                "command": {"type": "string", "description": "Shell command to run, e.g. 'python -m pytest -q'."},
                "setup": {"type": "string", "description": "Shell command run before it in each checkout, e.g. 'npm ci'."},
                "timeout": {"type": "number", "description": "Seconds per run (default 600)."},
                "max_experiments": {"type": "integer", "description": "Experiment budget (default 60)."},
                "layout": {"type": "string", "enum": ["clone", "worktree"]},
            },
            "required": ["repo", "command"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True,
                        "openWorldHint": True},
    },
    {
        "name": "cloneparity_list",
        "title": "List local-only state",
        "description": ("List what a fresh clone of the repository would not have: ignored, untracked, modified and "
                        "deleted paths, plus withheld secret-looking files. Runs nothing."),
        "inputSchema": {"type": "object", "properties": _COMMON, "required": ["repo"]},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
]


def _options(args: dict, command: str = "") -> Options:
    return Options(
        command=command, setup=args.get("setup") or None,
        timeout=float(args.get("timeout", 600)), max_experiments=int(args.get("max_experiments", 60)),
        excludes=list(args.get("exclude", [])), env_names=list(args.get("env", [])),
        isolate_env=bool(args.get("isolate_env", False)), layout=args.get("layout", "clone"),
    )


def call_tool(name: str, args: dict) -> dict:
    if not isinstance(args.get("repo"), str):
        raise UsageError("'repo' is required")
    if name == "cloneparity_list":
        found = Analyzer(args["repo"], _options(args)).discover()
        data = {"candidates": [{"kind": c.kind, "path": c.path} for c in found.candidates],
                "withheld": found.withheld, "excluded": found.excluded, "skipped": found.skipped}
        lines = [f"{c['kind']}: {c['path']}" for c in data["candidates"]]
        lines += [f"withheld: {k} ({v})" for k, v in found.withheld.items()]
        text = "\n".join(lines) or "No local-only state: a fresh clone has everything this working tree has."
        return {"content": [{"type": "text", "text": text}], "structuredContent": data, "isError": False}
    if name == "cloneparity_check":
        command = args.get("command")
        if not isinstance(command, str) or not command.strip():
            raise UsageError("'command' is required")
        result = Analyzer(args["repo"], _options(args, command)).analyze()
        data = to_dict(result)
        return {"content": [{"type": "text", "text": to_markdown(result)}],
                "structuredContent": data, "isError": False}
    raise KeyError(name)


def handle(message: dict) -> dict | None:
    method = message.get("method")
    mid = message.get("id")
    params = message.get("params") or {}
    if mid is None:  # notification
        return None

    def ok(result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def err(code, text):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}

    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
        return ok({"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "cloneparity", "version": __version__},
                   "instructions": "Use cloneparity_check before claiming that a change works from a fresh clone."})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name")
        if name not in {t["name"] for t in TOOLS}:
            return err(-32602, f"unknown tool: {name}")
        try:
            return ok(call_tool(name, params.get("arguments") or {}))
        except (GitError, UsageError, ValueError, OSError) as exc:
            return ok({"content": [{"type": "text", "text": f"cloneparity error: {exc}"}], "isError": True})
    return err(-32601, f"method not found: {method}")


def serve(stdin=None, stdout=None) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            try:
                reply = handle(message) if isinstance(message, dict) else {
                    "jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
            except Exception as exc:  # keep the server alive
                traceback.print_exc(file=sys.stderr)
                reply = {"jsonrpc": "2.0", "id": message.get("id"),
                         "error": {"code": -32603, "message": f"internal error: {exc}"}}
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()
    return 0
