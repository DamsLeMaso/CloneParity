"""Experimental evidence workflows; no writes to the original repository.

Commands and patches are trusted user inputs, not an OS sandbox.
Guardian generates configuration for explicit review, never installs hooks.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from .engine import UsageError
from .gitutil import GitError, git, head_commit, remove_tree, repo_root
from .projectconfig import load_config
from .proof import _capture, _make_checkout, _private_seed, prove
from .workspace import is_link

PATCH_LIMIT = 8 * 1024 * 1024
EVENT_LIMIT = 1024 * 1024
SNAPSHOT_LIMIT = 512 * 1024 * 1024
HOOK_TIMEOUT = 60


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True,
                                     separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def _proof_args(root, repeat, timeout, against_head=False, expected=None):
    return SimpleNamespace(repo=str(root), repeat=repeat, timeout=timeout,
                           max_mib=512, isolate_env=False, against_head=against_head,
                           expect_snapshot=expected, plan=False, copy_objects=True,
                           reuse_checkout=False)


def _contract(root):
    config = load_config(root)
    if config is None:
        raise UsageError("Guardian requires a reviewed cloneparity.json; run cloneparity init first")
    return config, _hash({"schema": 1, "root": os.path.normcase(str(root)),
                          "config": config, "timeout": HOOK_TIMEOUT})


def guardian_preview(repo):
    root = repo_root(repo)
    config, digest = _contract(root)
    # The generated shell command contains only a fixed executable and hex.
    # No user path or test command is interpolated into the hook shell.
    hook = {"hooks": {"Stop": [{"hooks": [{"type": "command",
             "command": "cloneparity guardian-hook --contract " + digest,
             "timeout": 300}]}]}}
    return {"guardian_schema": 1, "contract_sha256": digest, "configuration": config,
            "claude": {"path": ".claude/settings.local.json", "fragment": hook},
            "codex": {"path": ".codex/hooks.json", "fragment": hook},
            "installed": False,
            "limitations": ["Review and merge the fragment manually; trust the hook in your agent.",
                            "Runs on every Stop in this project, including non-coding turns.",
                            "One continuation at most when the runtime sets stop_hook_active.",
                            "Passing is scoped to the configured test, not correctness."]}


def _hook_notice(reason, active=False):
    message = "CloneParity Guardian: " + reason
    if active:
        return {"systemMessage": message + " Verification is not accepted. Report the blocker."}
    return {"decision": "block", "reason": message +
            " Review the failure; do not claim verification succeeded. Do not change the approved "
            "test contract or bypass the hook. If blocked, report the limitation."}


def guardian_event(event, expected, cwd=None):
    # Never use the transcript or commands supplied by the event.
    if not isinstance(event, dict) or event.get("hook_event_name") != "Stop":
        return {"systemMessage": "CloneParity Guardian: invalid Stop event; not verified."}
    active = event.get("stop_hook_active")
    if type(active) is not bool:
        return {"systemMessage": "CloneParity Guardian: missing continuation flag; not verified."}
    try:
        if not isinstance(event.get("cwd"), str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
            return _hook_notice("invalid contract or project.", active)
        root = repo_root(cwd or Path.cwd())
        if repo_root(event["cwd"]) != root:
            return _hook_notice("event project does not match hook working directory.", active)
        config, digest = _contract(root)
        if digest != expected:
            return _hook_notice("approved command or repository changed; review and regenerate the hook.", active)
        data, code = prove(_proof_args(root, 1, HOOK_TIMEOUT), config["command"], config["setup"])
        # The contract itself may change while a command runs.
        if _contract(root)[1] != digest:
            return _hook_notice("test contract changed during verification.", active)
        if (code == 0 and data.get("snapshot_status") == "passed"
                and data.get("source_unchanged") is True and data.get("cleanup_ok") is True):
            return {"systemMessage": "CloneParity Guardian: configured test passed for snapshot "
                    + data["snapshot_sha256"] + ". This is scoped working-snapshot evidence."}
        return _hook_notice("working snapshot not accepted ("
                            + str(data.get("snapshot_status", "unknown")) + ").", active)
    except (UsageError, GitError, OSError, ValueError):
        return _hook_notice("verification unavailable; inspect the local configuration and run prove manually.", active)


def _read_patch(path):
    path = Path(path).absolute()
    if is_link(path):
        raise UsageError("patch must be a regular, non-linked file")
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_size > PATCH_LIMIT:
        raise UsageError("patch must be a regular file of at most 8 MiB")
    with path.open("rb") as stream:
        raw = stream.read(PATCH_LIMIT + 1)
    if not raw or len(raw) > PATCH_LIMIT:
        raise UsageError("empty or oversized patch")
    return raw, hashlib.sha256(raw).hexdigest()


def verify_patch(args, command, setup):
    root = repo_root(args.repo)
    before = _capture(root, SNAPSHOT_LIMIT)
    raw, digest = _read_patch(args.patch)
    data = {"patch_schema": 1, "base": before.head, "patch_sha256": digest,
            "patch_bytes": len(raw), "applied_to_source": False, "source_unchanged": None,
            "cleanup_ok": None, "proof": None, "status": "planned",
            "limitations": ["The patch is tested privately and never applied to the source.",
                            "Tests may themselves be changed by the patch; review their coverage.",
                            "Trusted tests can access external host state."]}
    if args.base != before.head or (args.expect_patch is not None and args.expect_patch != digest):
        data["status"] = "stale_input"
        return data, 2
    if args.plan:
        return data, 0
    if args.expect_patch is None:
        raise UsageError("execution requires --expect-patch from a reviewed --plan")
    work = Path(tempfile.mkdtemp(prefix="cp-patch-")).resolve()
    if work.is_relative_to(root):
        work.rmdir()
        raise UsageError("temporary patch directory must be outside the repository")
    try:
        seed = _private_seed(root, work, before.head)
        dest = work / "candidate"
        _make_checkout(seed, dest, before.head, True)
        patchfile = work / "reviewed.patch"
        patchfile.write_bytes(raw)
        try:
            git(["apply", "--index", "--", str(patchfile)], dest)
        except GitError:
            data["status"] = "patch_not_applicable"
            code = 2
        else:
            candidate = _capture(dest, SNAPSHOT_LIMIT)
            if not candidate.entries:
                raise UsageError("patch produced no supported changes")
            evidence, code = prove(_proof_args(dest, args.repeat, args.timeout, True,
                                               candidate.fingerprint), command, setup)
            data["proof"] = evidence
            data["status"] = ("verified_improvement" if code == 0
                              and evidence["comparison"] == "observed_improvement"
                              and evidence.get("cleanup_ok") is True
                              and evidence.get("source_unchanged") is True
                              else "not_verified")
            if data["status"] != "verified_improvement" and code == 0:
                code = 2
        try:
            data["source_unchanged"] = _capture(root, SNAPSHOT_LIMIT) == before
        except (UsageError, GitError, OSError):
            data["source_unchanged"] = False
        if not data["source_unchanged"]:
            data["status"], code = "source_changed", 2
    finally:
        data["cleanup_ok"] = remove_tree(work)
    if not data["cleanup_ok"]:
        data["status"], code = "cleanup_failed", 2
    return data, code


def battle(args, command, setup):
    roots = [repo_root(args.left), repo_root(args.right)]
    if roots[0] == roots[1]:
        raise UsageError("Agent Battle requires two distinct working directories")
    snapshots = [_capture(root, SNAPSHOT_LIMIT) for root in roots]
    if snapshots[0].head != snapshots[1].head:
        raise UsageError("Agent Battle requires the same exact committed HEAD on both sides")
    data = {"battle_schema": 1, "base": snapshots[0].head, "winner": None,
            "status": "planned", "source_unchanged": None,
            "snapshots": [s.fingerprint for s in snapshots], "proofs": [],
            "limitations": ["Same explicit test contract, sequential runs; not a model-quality ranking.",
                            "External environment, test coverage and test-file changes may differ.",
                            "No merge, application or automatic agent launch."]}
    if args.plan:
        return data, 0
    for root, snapshot in zip(roots, snapshots):
        evidence, code = prove(_proof_args(root, args.repeat, args.timeout, False,
                                           snapshot.fingerprint), command, setup)
        data["proofs"].append(evidence)
    try:
        stable = all(_capture(root, SNAPSHOT_LIMIT) == snapshot
                     for root, snapshot in zip(roots, snapshots))
    except (UsageError, GitError, OSError):
        stable = False
    data["source_unchanged"] = stable
    if not stable:
        data["status"] = "source_changed"
        return data, 2
    states = [p.get("snapshot_status") if p.get("cleanup_ok") is True
              and p.get("source_unchanged") is True else "inconclusive" for p in data["proofs"]]
    if states == ["passed", "failed"]:
        data["winner"], data["status"] = "left", "one_passed"
    elif states == ["failed", "passed"]:
        data["winner"], data["status"] = "right", "one_passed"
    elif states == ["passed", "passed"]:
        data["status"] = "both_passed"
    elif states == ["failed", "failed"]:
        data["status"] = "both_failed"
        return data, 1
    else:
        data["status"] = "inconclusive"
        return data, 2
    return data, 0


def _execution_args(parser, seconds):
    parser.add_argument("--setup", help="explicit trusted setup command")
    parser.add_argument("--timeout", type=seconds, default=600)
    parser.add_argument("--repeat", type=int, choices=(1, 2, 3), default=2)
    parser.add_argument("--plan", action="store_true", help="inspect only; execute nothing")
    import argparse
    parser.add_argument("command", nargs=argparse.REMAINDER)


def add_parsers(sub, seconds):
    p = sub.add_parser("guardian", help="preview a pinned, opt-in Stop-hook configuration")
    p.add_argument("--repo", default=".")
    p = sub.add_parser("guardian-hook", help="read a Claude/Codex Stop event on stdin")
    p.add_argument("--contract", required=True)
    p = sub.add_parser("verify-patch", help="verify a reviewed patch against its exact base privately")
    p.add_argument("--repo", default=".")
    p.add_argument("--patch", required=True)
    p.add_argument("--base", required=True, help="exact full HEAD object ID")
    p.add_argument("--expect-patch", help="reviewed patch SHA-256, mandatory for execution")
    _execution_args(p, seconds)
    p = sub.add_parser("battle", help="compare two same-HEAD worktrees under one explicit test contract")
    p.add_argument("--left", required=True)
    p.add_argument("--right", required=True)
    _execution_args(p, seconds)


def run(args):
    from .workflow import _redact
    if args.action == "guardian":
        data, code = guardian_preview(args.repo), 0
    elif args.action == "guardian-hook":
        try:
            raw = sys.stdin.read(EVENT_LIMIT + 1)
            event = json.loads(raw) if len(raw) <= EVENT_LIMIT else None
        except (ValueError, RecursionError, OSError):
            event = None
        data, code = guardian_event(event, args.contract), 0
    else:
        cmd = list(args.command or [])
        if cmd and cmd[0] == "--":
            cmd.pop(0)
        if not cmd and not args.plan:
            raise UsageError("provide a reviewed explicit test command after --")
        command = cmd[0] if len(cmd) == 1 else cmd
        fn = verify_patch if args.action == "verify-patch" else battle
        data, code = fn(args, command, args.setup)
    print(json.dumps(_redact(data), indent=2, ensure_ascii=True))
    return code
