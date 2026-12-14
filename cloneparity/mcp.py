"""Model Context Protocol server (JSON-RPC 2.0 over stdio), no dependency.

Newline-delimited UTF-8 JSON on stdin/stdout, as the MCP stdio transport
specifies; diagnostics go to stderr only. Tool calls run in worker threads,
so `ping` and `notifications/cancelled` are answered while an analysis
runs. A cancelled call, or the client closing stdin, stops the command's
process tree and removes the work directory. When the client sends a
progress token, every experiment is reported with `notifications/progress`.
"""

from __future__ import annotations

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
    "repo": {"type": "string", "description": "Absolute path of the git repository (or a directory inside it)."},
    "exclude": {"type": "array", "items": {"type": "string"}, "description": "Glob patterns to ignore."},
    "env": {"type": "array", "items": {"type": "string"},
            "description": "Environment variable names to test as possible local dependencies."},
    "isolate_env": {"type": "boolean", "description": "Run with a minimal environment; other variables become candidates."},
}
_RUN = {
    **_COMMON,
    "command": {"type": "string", "description": "Shell command to run, e.g. 'python -m pytest -q' or 'npm test'."},
    "setup": {"type": "string", "description": "Shell command run first in each checkout, e.g. 'npm ci'."},
    "siblings": {"type": "array", "items": {"type": "string"},
                 "description": "Other repositories the command reads at ../NAME, as 'NAME' or 'NAME=PATH' "
                                "(PATH relative to the repository's parent). Each checkout gets a clean checkout "
                                "of their HEAD there."},
    "timeout": {"type": "number", "description": "Seconds per run (default 600)."},
    "layout": {"type": "string", "enum": ["clone", "worktree"]},
    "format": {"type": "string", "enum": ["summary", "markdown", "json"],
               "description": "Result size: 'summary' (default, a few lines), 'markdown' (full report) "
                              "or 'json' (everything, including every experiment)."},
}
_RUNS_COMMANDS = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True}

TOOLS = [
    {
        "name": "cloneparity_verify",
        "title": "Does a fresh clone pass?",
        "description": (
            "Fast gate before claiming a change works: run the command in a fresh checkout of HEAD (never in the "
            "repository itself). One run if it passes; on failure, one more run with all local state to tell "
            "'depends on something not committed' (broken) from 'fails anyway' (baseline_failed). "
            "Uncommitted changes are NOT part of HEAD: commit first, or use cloneparity_check."),
        "inputSchema": {"type": "object", "properties": _RUN, "required": ["repo", "command"]},
        "annotations": _RUNS_COMMANDS,
    },
    {
        "name": "cloneparity_check",
        "title": "Find what a fresh clone is missing",
        "description": (
            "Run a build or test command in fresh checkouts of HEAD and find the minimal set of local, uncommitted "
            "items (git-ignored files, untracked files, local edits, environment variables) it needs to pass, with "
            "verification and suggested fixes (.worktreeinclude lines, setup commands, files to commit). Status: "
            "parity, broken, inconclusive or baseline_failed; for baseline_failed, causes with effect 'breaks' are local "
            "items (stale build output, leftover files, local edits, variables) that make the command fail; other "
            "causes are items it needs. Each experiment runs the command once, so this can "
            "take minutes: raise the client's tool timeout."),
        "inputSchema": {"type": "object", "properties": {
            **_RUN, "max_experiments": {"type": "integer", "description": "Experiment budget (default 60)."}},
            "required": ["repo", "command"]},
        "annotations": _RUNS_COMMANDS,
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
_TOOL_NAMES = {t["name"] for t in TOOLS}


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
    keep = ("status", "exit_code", "message", "confirmed", "causes", "fixes", "alternative", "absolute_paths",
            "warnings", "repo", "commit", "duration", "version")
    out = {k: d[k] for k in keep if d.get(k) not in (None, [], {}, "")}
    out["experiments"] = len(d["experiments"])
    return out


def call_tool(name: str, args: dict, log=None, cancel=None) -> dict:
    if not isinstance(args, dict):
        raise InvalidParams("'arguments' must be an object")
    repo = args.get("repo")
    if not isinstance(repo, str) or not repo:
        raise InvalidParams("'repo' is required")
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
            worker = threading.Thread(target=self._call, args=(mid, name, params, event), daemon=True)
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
        except (GitError, UsageError, ValueError, OSError) as exc:
            self._reply(mid, {"content": [{"type": "text", "text": f"cloneparity error: {clean_text(str(exc))}"}],
                              "isError": True})
        except Exception as exc:  # keep the server alive
            traceback.print_exc(file=sys.stderr)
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
