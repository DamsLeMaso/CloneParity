"""MCP adapter: explicit, snapshot-bound execution; no implicit approval."""
from __future__ import annotations

import json
from types import SimpleNamespace

from .policy import digest
from .projectconfig import _credential_check
from .proof import prove


def call_proof(repo, args, log=None, cancel=None):
    from .mcp import _get, _timeout, InvalidParams
    from .workflow import _redact
    allowed = {"repo", "argv", "setup", "timeout", "repeat", "against_head",
               "isolate_env", "execute", "expect_contract"}
    if args.keys() - allowed:
        raise InvalidParams("unknown proof argument")
    argv = _get(args, "argv", list)
    if not argv or not argv[0].strip() or len(argv) > 128 or any("\0" in s or len(s) > 8192 for s in argv):
        raise InvalidParams("argv must be a bounded nonempty argument array")
    setup = _get(args, "setup", str)
    if setup is not None and (not setup.strip() or "\0" in setup):
        raise InvalidParams("setup must be a trusted nonempty shell command")
    _credential_check({"command": argv, "setup": setup})
    repeat = _get(args, "repeat", int, 1)
    if repeat not in (1, 2, 3):
        raise InvalidParams("repeat must be 1, 2 or 3")
    timeout = _timeout(_get(args, "timeout", float, 600.0))
    against_head = _get(args, "against_head", bool, False)
    isolate_env = _get(args, "isolate_env", bool, False)
    execute = _get(args, "execute", bool, False)
    expected = _get(args, "expect_contract", str)
    options = SimpleNamespace(repo=repo, repeat=repeat, timeout=timeout, max_mib=512,
                              isolate_env=isolate_env, against_head=against_head,
                              plan=True, copy_objects=True, reuse_checkout=False,
                              expect_snapshot=None)
    plan, _ = prove(options, argv, setup, cancel=cancel)
    contract = digest([1, plan["source_head"], plan["snapshot_sha256"], argv, setup,
                       repeat, timeout, against_head, isolate_env])
    data = {"schema": 1, "contract_sha256": contract, "source_head": plan["source_head"],
            "snapshot_sha256": plan["snapshot_sha256"], "argv": argv, "setup": setup,
            "repeat": repeat, "timeout": timeout, "against_head": against_head,
            "isolate_env": isolate_env, "changed_path_count": len(plan["captured_files"]),
            "executed": False, "status": "planned", "exit_code": None,
            "limitations": ["Scope is a captured working snapshot, not a future commit.",
                            "Trusted commands are not sandboxed. Contract hashes are not signatures."]}
    if execute:
        if expected != contract:
            data.update(status="stale_or_unapproved_contract", exit_code=2)
        else:
            if log:
                log("Running reviewed snapshot proof")
            options.plan = False
            options.expect_snapshot = plan["snapshot_sha256"]
            proof, code = prove(options, argv, setup, cancel=cancel)
            data.update(executed=True, status=proof["snapshot_status"], exit_code=code,
                        comparison=proof["comparison"], cleanup_ok=proof["cleanup_ok"],
                        source_unchanged=proof["source_unchanged"],
                        timings=proof["timing_seconds"])
            for group in ("candidate_runs", "head_runs"):
                data[group] = [{k: run[k] for k in ("status", "phase", "exit_code", "duration_seconds")}
                               for run in proof[group]]
    data = _redact(data)
    return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=True)}],
            "structuredContent": data, "isError": False}
