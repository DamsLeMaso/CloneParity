"""Experimental evidence workflows; no writes to the original repository.

Commands and patches are trusted user inputs, not an OS sandbox.
Guardian previews configuration and only writes new project-local hook files
when explicitly requested. It never trusts a hook or changes permissions.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from .engine import UsageError
from .gitutil import (GitError, _env, _path_is_reparse, git, head_commit, remove_tree,
                      repo_root, stat_change_ns)
from .projectconfig import load_config
from .proof import _capture, _file_info, _make_checkout, _path, _private_seed, prove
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


def _read_bounded(path, limit, label):
    before = path.lstat()
    if (not stat.S_ISREG(before.st_mode) or before.st_size > limit
            or before.st_nlink != 1
            or getattr(before, "st_file_attributes", 0) & 0x400
            or _path_is_reparse(path)):
        raise UsageError(label)
    before_change = stat_change_ns(before, path=path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise UsageError(label) from exc
    try:
        opened = os.fstat(fd)
        if ((opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                or not stat.S_ISREG(opened.st_mode) or opened.st_size != before.st_size
                or opened.st_nlink != 1
                or getattr(opened, "st_file_attributes", 0) & 0x400):
            raise UsageError(label)
        chunks = []
        remaining = limit + 1
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        after = os.fstat(fd)
        after_change = stat_change_ns(after, fd=fd)
    finally:
        os.close(fd)
    stamp = lambda st, change: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, change, st.st_mode)
    if (len(raw) > limit or len(raw) != before.st_size
            or stamp(before, before_change) != stamp(after, after_change)
            or _path_is_reparse(path)):
        raise UsageError(label)
    return raw


def guardian_install(repo, target):
    """Create one new hook file; never merge, replace or trust existing settings."""
    root = repo_root(repo)
    data = guardian_preview(root)
    config = data[target]
    path = root / config["path"]
    payload = (json.dumps(config["fragment"], indent=2, ensure_ascii=True) + "\n").encode()
    if is_link(path.parent) or is_link(path):
        raise UsageError("refusing linked Guardian settings path")
    path.parent.mkdir(exist_ok=True)
    if is_link(path.parent) or not path.parent.is_dir():
        raise UsageError("refusing unsafe Guardian settings directory")
    try:
        with path.open("xb") as stream:
            stream.write(payload)
        status = "created"
    except FileExistsError:
        if is_link(path) or not stat.S_ISREG(path.lstat().st_mode):
            raise UsageError("existing Guardian settings are not a regular file")
        old = _read_bounded(path, len(payload) + 1,
                            "existing settings preserved; manually merge the reviewed preview")
        if old != payload:
            raise UsageError("existing settings preserved; manually merge the reviewed preview")
        status = "already_present"
    data["installed"] = True
    data["installation"] = {"target": target, "path": config["path"], "status": status,
                            "runtime_trust_granted": False}
    return data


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
        if (not isinstance(event.get("cwd"), str) or not Path(event["cwd"]).is_absolute()
                or not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected)):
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
    except Exception:
        # A failed adapter must never emit a success verdict, nor leak arbitrary
        # exception details into the agent context. Do not swallow interrupts.
        return _hook_notice("verification unavailable; inspect the local configuration and run prove manually.", active)


def _read_patch(path):
    path = Path(path).absolute()
    if is_link(path):
        raise UsageError("patch must be a regular, non-linked file")
    raw = _read_bounded(path, PATCH_LIMIT, "patch must be a regular file of at most 8 MiB")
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


def _repair_selection(root, paths, base):
    if not 1 <= len(paths) <= 16 or len(set(paths)) != len(paths):
        raise UsageError("select 1 to 16 distinct exact file paths")
    entries = []
    remaining = PATCH_LIMIT
    for name in sorted(paths):
        path = _path(root, name)
        # Exact paths only, no Git pathspec expansion. Do not repair a path
        # already present in the committed tree (including a directory).
        if git(["--literal-pathspecs", "ls-tree", "-z", base, "--", name], root):
            raise UsageError("repair-missing only accepts files absent from HEAD")
        size, digest, executable = _file_info(path, name, remaining)
        entries.append([name, size, digest, executable])
        remaining -= size
    return entries


def repair_missing(args, command, setup):
    root = repo_root(args.repo)
    before = _capture(root, SNAPSHOT_LIMIT)
    if args.base != before.head:
        return {"status": "stale_base", "base": before.head}, 2
    entries = _repair_selection(root, args.path, before.head)
    selection = _hash([before.head, entries])
    data = {"repair_schema": 1, "base": before.head,
            "selection_sha256": selection, "paths": [e[0] for e in entries],
            "status": "planned", "patch_sha256": None, "patch_written": False,
            "applied_to_source": False, "source_unchanged": None,
            "cleanup_ok": None, "verification": None,
            "limitations": ["Only explicitly selected missing regular files; no AI synthesis.",
                            "Secret detection is heuristic; review the resulting patch.",
                            "A passing test does not establish that committing a file is the right design."]}
    if args.expect_selection is not None and args.expect_selection != selection:
        data["status"] = "stale_selection"
        return data, 2
    if args.plan:
        return data, 0
    if not args.expect_selection or not args.output:
        raise UsageError("execution requires --expect-selection and --output")
    output = Path(args.output).absolute()
    if (os.path.lexists(output) or not output.parent.is_dir()
            or output.resolve().is_relative_to(root)):
        raise UsageError("output must be a new file in an existing folder outside the source")
    work = Path(tempfile.mkdtemp(prefix="cp-repair-")).resolve()
    if work.is_relative_to(root):
        work.rmdir()
        raise UsageError("temporary repair directory must be outside the repository")
    raw = None
    code = 2
    try:
        seed = _private_seed(root, work, before.head)
        dest = work / "candidate"
        _make_checkout(seed, dest, before.head, True)
        for name, size, digest, executable in entries:
            src, target = _path(root, name), _path(dest, name)
            if _file_info(src, name, size) != (size, digest, executable):
                raise UsageError("selected file changed during repair")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target, follow_symlinks=False)
            if _file_info(target, name, size) != (size, digest, executable):
                raise UsageError("selected file copy could not be verified")
        git(["--literal-pathspecs", "add", "-f", "--", *data["paths"]], dest)
        staged = _capture(dest, SNAPSHOT_LIMIT)
        if {e.path for e in staged.entries} != set(data["paths"]):
            raise UsageError("repair staged unexpected paths")
        # Preserve patch bytes exactly, including binary patches and line endings.
        result = subprocess.run(["git", "diff", "--cached", "--binary", "--full-index",
                                 "--no-ext-diff", "--no-textconv", "HEAD", "--"],
                                cwd=dest, env=_env(), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        if result.returncode or not result.stdout or len(result.stdout) > PATCH_LIMIT:
            raise UsageError("generated patch is empty, oversized or unavailable")
        raw = result.stdout
        patchfile = work / "candidate.patch"
        patchfile.write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        data["patch_sha256"] = digest
        evidence, code = verify_patch(SimpleNamespace(repo=str(root), patch=str(patchfile),
                                      base=before.head, expect_patch=digest, plan=False,
                                      repeat=args.repeat, timeout=args.timeout), command, setup)
        data["verification"] = evidence
        data["status"] = evidence["status"]
        try:
            stable = (_capture(root, SNAPSHOT_LIMIT) == before
                      and _repair_selection(root, args.path, before.head) == entries)
        except (UsageError, GitError, OSError):
            stable = False
        data["source_unchanged"] = stable
        if not stable:
            data["status"], code = "source_changed", 2
    finally:
        data["cleanup_ok"] = remove_tree(work)
    if not data["cleanup_ok"]:
        data["status"], code = "cleanup_failed", 2
    if code == 0 and data["status"] == "verified_improvement":
        if output.resolve().is_relative_to(root):
            raise UsageError("output location changed during repair")
        with output.open("xb") as stream:
            stream.write(raw)
        data["patch_written"] = True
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
    p = sub.add_parser("guardian", help="preview or explicitly install a pinned project Stop hook")
    p.add_argument("--repo", default=".")
    p.add_argument("--install", action="store_true", help="create a new settings file only; never overwrite")
    p.add_argument("--target", choices=("claude", "codex"), help="required for --install")
    p = sub.add_parser("guardian-hook", help="read a Claude/Codex Stop event on stdin")
    p.add_argument("--contract", required=True)
    p = sub.add_parser("verify-patch", help="verify a reviewed patch against its exact base privately")
    p.add_argument("--repo", default=".")
    p.add_argument("--patch", required=True)
    p.add_argument("--base", required=True, help="exact full HEAD object ID")
    p.add_argument("--expect-patch", help="reviewed patch SHA-256, mandatory for execution")
    _execution_args(p, seconds)
    p = sub.add_parser("repair-missing", help="generate and verify a patch for selected missing files")
    p.add_argument("--repo", default=".")
    p.add_argument("--base", required=True, help="exact full HEAD object ID")
    p.add_argument("--path", action="append", required=True, help="exact missing file path, repeatable")
    p.add_argument("--expect-selection", help="reviewed selection fingerprint, mandatory for execution")
    p.add_argument("--output", help="new patch file outside the source, written only on verified improvement")
    _execution_args(p, seconds)
    p = sub.add_parser("battle", help="compare two same-HEAD worktrees under one explicit test contract")
    p.add_argument("--left", required=True)
    p.add_argument("--right", required=True)
    _execution_args(p, seconds)


def run(args):
    from .workflow import _redact
    if args.action == "guardian":
        if args.install and not args.target:
            raise UsageError("Guardian installation requires --target claude or --target codex")
        data = guardian_install(args.repo, args.target) if args.install else guardian_preview(args.repo)
        code = 0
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
        fn = {"verify-patch": verify_patch, "repair-missing": repair_missing,
              "battle": battle}[args.action]
        data, code = fn(args, command, args.setup)
    print(json.dumps(_redact(data), indent=2, ensure_ascii=True))
    return code
