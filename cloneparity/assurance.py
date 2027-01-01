"""Local assurance: reviewed impact policy, proof receipts, reduction and performance."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import stat
from pathlib import Path
from types import SimpleNamespace

from . import __version__
from .engine import UsageError
from .gitutil import repo_root, _env, git_version, stat_change_ns
from . import proof_cache
from .policy import MAX_POLICY_BYTES, PolicyError, digest, parse_policy, plan
from .projectconfig import _credential_check
from .proof import _capture, _path, prove
from .harness_audit import audit_protected
from .experiments import LIMIT, Session, regression, performance
from .workspace import is_link

REPORT_LIMIT = 4 * 1024 * 1024


def _external(root, path):
    p = Path(path).absolute()
    if is_link(p) or p.resolve().is_relative_to(root):
        raise UsageError("policy and evidence files must be outside the source and not linked")
    return p


def _read(root, path, limit):
    p = _external(root, path)
    st = p.lstat()
    if (not stat.S_ISREG(st.st_mode) or st.st_size > limit or st.st_nlink != 1
            or getattr(st, "st_file_attributes", 0) & 0x400):
        raise UsageError("expected bounded regular file")
    before_change = stat_change_ns(st, path=p)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(p, flags)
    except OSError as exc:
        raise UsageError("expected bounded regular file") from exc
    try:
        opened = os.fstat(fd)
        if ((opened.st_dev, opened.st_ino) != (st.st_dev, st.st_ino)
                or not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or opened.st_size != st.st_size):
            raise UsageError("expected bounded regular file")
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
    stamp = lambda s, change: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, change, s.st_mode)
    if len(raw) > limit:
        raise UsageError("file exceeds size budget")
    if len(raw) != st.st_size or stamp(st, before_change) != stamp(after, after_change):
        raise UsageError("file changed while reading")
    return raw


def _load(root, path):
    raw = _read(root, path, MAX_POLICY_BYTES)
    try:
        policy = parse_policy(raw)
    except PolicyError as exc:
        raise UsageError(str(exc)) from exc
    for cmd in [policy["full"], *(c["command"] for c in policy["components"].values())]:
        _credential_check({"command": cmd, "setup": policy["setup"]})
    return policy, hashlib.sha256(raw).hexdigest()


def inspect_policy(repo, policy_path):
    root = repo_root(repo)
    policy, policy_hash = _load(root, policy_path)
    snapshot = _capture(root, LIMIT)
    impact = plan(policy, [(e.path, e.kind) for e in snapshot.entries])
    return root, snapshot, policy, policy_hash, impact


def preview(repo, policy_path):
    root, snapshot, policy, policy_hash, impact = inspect_policy(repo, policy_path)
    status = ("stale_base" if snapshot.head != policy["base"] else
              "protected_changes_require_review" if impact["protected"] else "not_executed")
    return {"schema": 1, "source_head": snapshot.head, "approved_base": policy["base"],
            "snapshot_sha256": snapshot.fingerprint, "policy_sha256": policy_hash,
            "impact": impact, "executed": False, "acceptance": status,
            "harness_audit": audit_protected(root, snapshot, impact["protected"], _env(), _path)
            if status == "protected_changes_require_review" else None,
            "limitations": ["Declared dependencies may be incomplete; unknown paths force full tests.",
                            "Protected edits require independent review. This is not a security sandbox."]}


def _prior(root, path, identity):
    # An untrusted, unsigned prior report is NEVER sufficient to skip execution.
    if not path:
        return "not_requested"
    try:
        old = json.loads(_read(root, path, REPORT_LIMIT).decode("utf-8"))
        if (isinstance(old, dict) and old.get("evidence_identity") == identity
                and old.get("acceptance") == "full_pass" and old.get("executed") is True
                and old.get("source_unchanged") is True):
            return "matching_prior_claim_not_revalidated"
    except (OSError, ValueError, UsageError, RecursionError):
        return "unavailable"
    return "no_matching_full_claim"


def _cache_inputs(args, root, evidence_identity):
    paths = (args.proof_cache, args.cache_key_file, args.environment_manifest)
    if not any(paths):
        if args.reuse_proof:
            raise UsageError("--reuse-proof requires all three proof cache inputs")
        return None
    if not all(paths) or args.affected:
        raise UsageError("proof caching requires all three external inputs and full scope")
    directory, key_path, manifest_path = (_external(root, path) for path in paths)
    if not directory.is_dir() or (os.name != "nt" and directory.stat().st_mode & 0o077):
        raise UsageError("proof cache directory must be existing and private (POSIX mode 0700)")
    slot = (directory / proof_cache.FILENAME).resolve()
    if slot in {key_path.resolve(), manifest_path.resolve()} or key_path.resolve() == manifest_path.resolve():
        raise UsageError("cache slot, key and environment manifest must be separate files")
    try:
        key = proof_cache._regular(key_path, 32, private=True)
        manifest = proof_cache._regular(manifest_path, proof_cache.MAX_MANIFEST_BYTES)
        if not manifest.strip():
            raise ValueError("empty environment manifest")
        fingerprint = proof_cache.identity(key, evidence_identity, root, manifest, git_version())
    except (OSError, ValueError) as exc:
        raise UsageError("invalid or unavailable proof cache inputs") from exc
    return directory, key, fingerprint


def assure(args):
    root, snapshot, policy, policy_hash, impact = inspect_policy(args.repo, args.policy)
    if "executor" in policy:
        raise UsageError("executor policies require commit-gate; assure must not run them on the host")
    scope = "affected" if args.affected and impact["scope"] == "affected" else "full"
    commands = impact["commands"] if scope == "affected" else [policy["full"]]
    identity = digest([__version__, snapshot.fingerprint, policy_hash, scope, commands,
                       args.repeat, args.timeout])
    data = {"schema": 1, "source_head": snapshot.head, "approved_base": policy["base"],
            "snapshot_sha256": snapshot.fingerprint,
            "policy_sha256": policy_hash, "evidence_identity": identity, "scope": scope,
            "impact": impact, "executed": False, "acceptance": "not_executed", "proofs": [],
            "source_unchanged": None, "prior_evidence": _prior(root, args.prior_report, identity),
            "limitations": ["External policy and commands require independent review.",
                            "Partial tests cannot establish full acceptance.",
                            "Unsigned prior reports never authorize reuse. Authenticated cache reuse requires explicit opt-in and trusted external inputs.",
                            "The graph is declared, not inferred; commands are not sandboxed."]}
    if snapshot.head != policy["base"]:
        data["acceptance"] = "stale_base"
        return data, 2
    if args.expect_policy is not None and args.expect_policy != policy_hash:
        data["acceptance"] = "stale_policy"
        return data, 2
    if args.expect_snapshot is not None and args.expect_snapshot != snapshot.fingerprint:
        data["acceptance"] = "stale_snapshot"
        return data, 2
    if impact["protected"]:
        data["acceptance"] = "protected_changes_require_review"
        data["harness_audit"] = audit_protected(root, snapshot, impact["protected"], _env(), _path)
        return data, 2
    budget_fields = (args.worker_memory_mib, args.memory_budget_mib,
                     args.worker_disk_mib, args.disk_budget_mib)
    if args.jobs == "auto" and not all(value is not None for value in budget_fields):
        raise UsageError("--jobs auto requires worker and total memory/disk budgets")
    if args.jobs != "auto" and any(value is not None for value in budget_fields):
        raise UsageError("batch resource budgets require --jobs auto")
    selected_jobs = args.jobs
    if args.jobs is not None:
        if not args.affected:
            raise UsageError("--jobs requires --affected")
        data["batch_plan"] = {"requested_jobs": args.jobs, "enabled": scope == "affected",
                              "tasks": len(commands) * args.repeat}
        if scope == "affected" and args.jobs == "auto":
            from .batch_budget import host_capacity, plan_workers
            resource_plan = plan_workers(len(commands) * args.repeat, *budget_fields, host_capacity())
            data["batch_plan"]["resource_plan"] = resource_plan
            selected_jobs = resource_plan["jobs"]
            if selected_jobs == 0:
                data["acceptance"] = "insufficient_batch_resources"
                return data, 2
    if args.plan:
        return data, 0
    if args.expect_policy != policy_hash or args.expect_snapshot != snapshot.fingerprint:
        raise UsageError("execution requires both reviewed SHA-256 values from --plan")
    cache = _cache_inputs(args, root, identity)
    if cache is not None:
        directory, key, fingerprint = cache
        cache_status, created = proof_cache.lookup(directory, key, fingerprint, args.cache_ttl)
        data["proof_cache"] = {"status": cache_status, "stored": False,
                               "reused": False, "created_unix": created,
                               "trust": "caller_declared_reproducible_environment"}
        if args.reuse_proof and cache_status == "hit":
            if (_capture(root, LIMIT) != snapshot or _load(root, args.policy)[1] != policy_hash
                    or _cache_inputs(args, root, identity) != cache):
                data["acceptance"] = "stale_evidence"
                return data, 2
            if proof_cache.lookup(directory, key, fingerprint, args.cache_ttl) == ("hit", created):
                data["source_unchanged"] = True
                data["acceptance"] = "cached_full_pass"
                data["proof_cache"]["reused"] = True
                return data, 0
        # A fresh attempt must not leave an old pass for the same identity
        # available if the new execution fails or is interrupted.
        invalidated = proof_cache.invalidate(directory, key, fingerprint)
        if not invalidated and cache_status == "hit":
            raise UsageError("cannot invalidate prior matching proof before fresh execution")
        data["proof_cache"]["prior_invalidated"] = invalidated
    if args.jobs is not None and scope == "affected":
        from .batch_validation import validate_batch
        data["executed"] = True
        batch = validate_batch(root, snapshot, commands, policy["setup"], args.repeat,
                               args.timeout, selected_jobs, lambda: _load(root, args.policy)[1] == policy_hash)
        data["proofs"] = batch.pop("proofs")
        data["source_unchanged"] = batch["source_unchanged"]
        data["acceptance"] = batch["status"]
        data["batch"] = batch
        data["executed"] = batch["completed_runs"] > 0
        return data, 1 if data["acceptance"] == "failed" else 2
    for command in commands:
        if _load(root, args.policy)[1] != policy_hash:
            data["acceptance"] = "stale_policy"
            return data, 2
        options = SimpleNamespace(repo=str(root), repeat=args.repeat, timeout=args.timeout,
                                  max_mib=512, isolate_env=False, against_head=False, plan=False,
                                  copy_objects=True, reuse_checkout=False,
                                  expect_snapshot=snapshot.fingerprint)
        data["executed"] = True
        proof, code = prove(options, command, policy["setup"])
        # Keep the receipt compact; no command output or environment data.
        data["proofs"].append({"snapshot": proof["snapshot_sha256"], "status": proof["snapshot_status"],
                               "cleanup_ok": proof["cleanup_ok"], "source_unchanged": proof["source_unchanged"],
                               "runs": [{"status": x["status"], "exit_code": x["exit_code"],
                                         "seconds": x["duration_seconds"]} for x in proof["candidate_runs"]]})
        data["source_unchanged"] = proof["source_unchanged"]
        if not proof["cleanup_ok"] or not proof["source_unchanged"] or code != 0:
            data["acceptance"] = "failed" if code == 1 and proof["cleanup_ok"] and proof["source_unchanged"] else "inconclusive"
            return data, 1 if data["acceptance"] == "failed" else 2
    data["source_unchanged"] = _capture(root, LIMIT) == snapshot
    if not data["source_unchanged"] or _load(root, args.policy)[1] != policy_hash:
        data["acceptance"] = "stale_evidence"
        return data, 2
    data["acceptance"] = "full_pass" if scope == "full" else "partial_pass"
    if cache is not None and scope == "full":
        try:
            if _cache_inputs(args, root, identity) == cache:
                data["proof_cache"]["stored"] = proof_cache.store(directory, key, fingerprint, args.cache_ttl)
            else:
                data["proof_cache"]["store_reason"] = "external inputs changed during execution"
        except (OSError, ValueError):
            data["proof_cache"]["store_reason"] = "external inputs unavailable after execution"
    return data, 0 if scope == "full" else 2


def _experiment(args):
    root = repo_root(args.repo)
    snapshot = _capture(root, LIMIT)
    paths = [e.path for e in snapshot.entries]
    data = {"schema": 1, "source_head": snapshot.head, "snapshot_sha256": snapshot.fingerprint,
            "changed_paths": paths, "status": "planned", "source_unchanged": None,
            "cleanup_ok": None, "runs": [],
            "limitations": ["Same trusted command on independent checkouts, not OS isolation.",
                            "Tests may be changed by candidate; independently review harness changes.",
                            "Failure equivalence is limited to exit code and optional output marker.",
                            "Wall time and platform-specific resource counters are observational, not statistical significance.",
                            "POSIX max RSS is not aggregate tree memory; Windows job peak is committed memory, not RSS."]}
    if args.expect_snapshot is not None and args.expect_snapshot != snapshot.fingerprint:
        data["status"] = "stale_snapshot"
        return data, 2
    if args.plan:
        return data, 0
    if args.expect_snapshot != snapshot.fingerprint:
        raise UsageError("execution requires reviewed --expect-snapshot from --plan")
    command = list(args.command or [])
    if command and command[0] == "--":
        command.pop(0)
    if not command:
        raise UsageError("provide a trusted command after --")
    # Keep argument-vector semantics; no implicit shell expansion.
    _credential_check({"command": command, "setup": args.setup})
    if not paths:
        data["status"] = "inconclusive"
        data["reason"] = "no working changes"
        return data, 2
    if args.action == "hunt" and len(paths) > 256:
        raise UsageError("hunt supports at most 256 changed files; split the candidate into reviewed increments")
    budget = args.max_experiments if args.action == "hunt" else 2 * (args.pairs + args.warmup)
    with Session(root, snapshot, command, args.setup, args.timeout, budget,
                 collect_resources=args.action == "perf") as session:
        if args.action == "hunt":
            result = regression(session, paths, args.repeat, args.failure_contains)
        else:
            result = performance(session, paths, args.pairs, args.threshold_percent,
                                 args.min_seconds, args.warmup, args.resource_threshold_percent)
    data.update(result)
    data.update(source_unchanged=session.source_unchanged, cleanup_ok=session.cleanup_ok,
                runs=session.runs, experiment_budget=budget)
    if not session.cleanup_ok or not session.source_unchanged:
        data["status"] = "inconclusive"
        data["reason"] = "source changed or cleanup incomplete"
        data["minimal_paths"] = None
    if args.action == "perf" and args.resource_guard:
        data["wall_status"] = data["status"]
        resource_status = data.get("resource_comparison", {}).get("status", "inconclusive")
        if data["status"] == "observed_slowdown" or resource_status == "observed_slowdown":
            if session.cleanup_ok and session.source_unchanged:
                data["status"] = "observed_slowdown"
        elif data["status"] == "inconclusive" or resource_status == "inconclusive":
            data["status"] = "inconclusive"
    if data["status"] in {"confirmed_1_minimal", "observed_speedup", "within_threshold"}:
        return data, 0
    return data, 1 if data["status"] == "observed_slowdown" else 2


def _bounded_int(low, high):
    def parse(value):
        n = int(value)
        if not low <= n <= high:
            raise argparse.ArgumentTypeError(f"expected integer between {low} and {high}")
        return n
    return parse


def _bounded_float(low, high):
    def parse(value):
        n = float(value)
        if not math.isfinite(n) or not low <= n <= high:
            raise argparse.ArgumentTypeError(f"expected number between {low} and {high}")
        return n
    return parse


def _jobs(value):
    if value == "auto":
        return value
    return _bounded_int(1, 4)(value)


def add_parsers(sub, seconds):
    p = sub.add_parser("assure", help="plan or execute a reviewed test policy with protected paths")
    p.add_argument("--repo", default=".")
    p.add_argument("--policy", required=True, help="reviewed external JSON policy")
    p.add_argument("--expect-policy")
    p.add_argument("--expect-snapshot")
    p.add_argument("--plan", action="store_true")
    p.add_argument("--affected", action="store_true", help="explicit partial test scope; never full acceptance")
    p.add_argument("--jobs", type=_jobs, help="opt-in shared-seed batch: 1..4 or auto with resource estimates; full fallback unchanged")
    for option in ("worker-memory-mib", "memory-budget-mib", "worker-disk-mib", "disk-budget-mib"):
        p.add_argument("--" + option, type=_bounded_int(1, 1024 * 1024),
                       help="MiB estimate/budget for auto jobs, excluding shared overhead")
    p.add_argument("--repeat", type=int, choices=(1, 2, 3), default=1)
    p.add_argument("--timeout", type=seconds, default=600)
    p.add_argument("--prior-report", help="unsigned prior claim for comparison only")
    p.add_argument("--proof-cache", help="existing private external directory for one authenticated receipt")
    p.add_argument("--cache-key-file", help="external file containing 32 random bytes; never pass key contents")
    p.add_argument("--environment-manifest", help="reviewed external environment/dependency manifest")
    p.add_argument("--cache-ttl", type=_bounded_int(1, proof_cache.MAX_TTL), default=900)
    p.add_argument("--reuse-proof", action="store_true", help="explicitly accept an authenticated recent full pass for trusted reproducible inputs")
    p.add_argument("--report", help="new report outside the source")
    for name, help_text in (("hunt", "minimize failure-inducing working changes"),
                            ("perf", "compare paired command wall times on HEAD and candidate")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--repo", default=".")
        p.add_argument("--plan", action="store_true")
        p.add_argument("--expect-snapshot")
        p.add_argument("--setup")
        p.add_argument("--timeout", type=seconds, default=600)
        p.add_argument("--report")
        if name == "hunt":
            p.add_argument("--repeat", type=int, choices=(1, 2, 3), default=2)
            p.add_argument("--max-experiments", type=_bounded_int(4, 100), default=30)
            p.add_argument("--failure-contains", help="optional literal marker in redacted output tail")
        else:
            p.add_argument("--pairs", type=int, choices=(3, 5, 7, 9), default=5)
            p.add_argument("--warmup", type=_bounded_int(0, 3), default=1)
            p.add_argument("--threshold-percent", type=_bounded_float(0.1, 1000), default=10)
            p.add_argument("--min-seconds", type=_bounded_float(0.001, 3600), default=0.1)
            p.add_argument("--resource-guard", action="store_true", help="require conclusive CPU and memory comparison as well as wall time")
            p.add_argument("--resource-threshold-percent", type=_bounded_float(0.1, 1000), default=10)
        p.add_argument("command", nargs=argparse.REMAINDER)


def run(args):
    from .workflow import _redact
    root = repo_root(args.repo)
    report = _external(root, args.report) if args.report else None
    if report is not None and (os.path.lexists(report) or not report.parent.is_dir()):
        raise UsageError("report must be a new file in an existing external directory")
    if args.action == "commit-gate":
        from .commit_gate import evaluate
        data, code = evaluate(args)
    else:
        data, code = assure(args) if args.action == "assure" else _experiment(args)
    data = _redact(data)
    if report is not None:
        if _external(root, report) != report:
            raise UsageError("report location changed")
        with report.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2, ensure_ascii=True)
            stream.write("\n")
    print(json.dumps(data, indent=2, ensure_ascii=True))
    return code
