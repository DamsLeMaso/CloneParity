"""Full fresh test gate for an already committed candidate in trusted CI."""
from __future__ import annotations

from types import SimpleNamespace
import subprocess
import json
import sys
from pathlib import Path

from . import __version__
from .assurance import _load
from .attestation import pins
from .commit_delta import OID, DeltaError, committed_delta
from .engine import UsageError
from .experiments import LIMIT
from .gitutil import GitError, _env, repo_root
from .policy import plan
from .proof import _capture, _relative, prove


def evaluate(args):
    root = repo_root(args.repo)
    policy, policy_hash = _load(root, args.policy)
    before = _capture(root, LIMIT)
    executor = policy.get("executor")
    boundary = "docker-linux" if executor else "host-trusted"
    data = {"schema": 1, "kind": "cloneparity.commit-gate", "version": __version__,
            "base": policy["base"], "candidate": before.head, "policy_sha256": policy_hash,
            "status": "inconclusive", "executed": False, "source_unchanged": None,
            "cleanup_ok": None, "scope": "full", "runs": [], "execution_boundary": boundary,
            "limitations": ["Unsigned evidence; trust depends on an independently controlled CI runner and policy.",
                            "No claim of adversarial isolation, signed provenance or SLSA compliance.",
                            "Protected-path rules are structural; tests do not establish complete correctness."]}
    def refuse(reason):
        data["status"] = reason
        return data, 2
    if not OID.fullmatch(args.candidate):
        raise UsageError("--candidate requires a full commit object ID")
    if args.candidate != before.head:
        return refuse("stale_candidate")
    if args.expect_policy != policy_hash:
        return refuse("stale_policy")
    if args.subject is not None or args.run_id is not None:
        if not args.subject or not args.run_id:
            raise UsageError("--subject and --run-id must be supplied together")
        try:
            identity = pins(args.subject, policy["base"], before.head, policy_hash,
                            args.run_id, __version__, boundary)
        except ValueError as exc:
            raise UsageError("invalid run identity") from exc
        data.update(identity)
    if before.entries:
        return refuse("dirty_checkout")
    try:
        changes = committed_delta(root, _env(), policy["base"], before.head)
        for path, _ in changes:
            _relative(path)
    except (DeltaError, UnicodeError, OSError, subprocess.SubprocessError, UsageError):
        return refuse("commit_delta_unavailable")
    impact = plan(policy, changes)
    data["changed_path_count"] = len(changes)
    # The committed gate also treats build/dependency inputs as reviewed
    # evaluator inputs, even if local assurance would only force full tests.
    data["protected_paths"] = sorted(set(impact["protected"]) | set(impact["global"]))
    if data["protected_paths"]:
        from .harness_audit import audit_committed
        data["harness_audit"] = audit_committed(root, policy["base"], before.head,
                                               data["protected_paths"], _env())
        return refuse("protected_changes_require_review")
    if args.plan:
        data["status"] = "planned"
        # A preview deliberately cannot satisfy a required CI check.
        return data, 2
    command, setup, timeout = policy["full"], policy["setup"], args.timeout
    if executor:
        if not sys.platform.startswith("linux") or timeout is None or not 1 <= timeout <= 86400:
            return refuse("executor_unavailable")
        script = Path(__file__).with_name("oci_executor.py").resolve()
        executable = Path(sys.executable).resolve()
        docker = Path(executor["docker_path"]).resolve()
        if any(path.is_relative_to(root) or not path.is_file() for path in (script, executable, docker)):
            return refuse("executor_unavailable")
        # Absolute trusted script + isolated Python: no candidate import path.
        command = [str(executable), "-I", str(script), "--config",
                   json.dumps(executor, separators=(",", ":")), "--timeout", str(timeout),
                   "--", *policy["full"]]
        setup = None
        timeout += 75
        data["limitations"].append("OCI relies on the trusted local Docker daemon, kernel, image and disposable runner.")
    options = SimpleNamespace(repo=str(root), repeat=args.repeat, timeout=timeout,
                              max_mib=512, isolate_env=True, against_head=False, plan=False,
                              copy_objects=True, reuse_checkout=False,
                              expect_snapshot=before.fingerprint)
    data["executed"] = True
    evidence, code = prove(options, command, setup)
    data["cleanup_ok"] = evidence["cleanup_ok"]
    data["runs"] = [{k: run[k] for k in ("status", "phase", "exit_code", "duration_seconds")}
                    for run in evidence["candidate_runs"]]
    try:
        stable = (_capture(root, LIMIT) == before and
                  committed_delta(root, _env(), policy["base"], before.head) == changes)
        current_policy = _load(root, args.policy)[1] == policy_hash
    except (DeltaError, GitError, UsageError, UnicodeError, OSError, subprocess.SubprocessError):
        stable = current_policy = False
    data["source_unchanged"] = stable and evidence["source_unchanged"] is True
    if not data["source_unchanged"] or not current_policy or data["cleanup_ok"] is not True:
        return refuse("stale_or_incomplete_evidence")
    if (code == 0 and evidence["source_head"] == before.head
            and evidence["snapshot_sha256"] == before.fingerprint
            and len(data["runs"]) == args.repeat
            and all(run["status"] == "passed" and run["phase"] == "command"
                    and run["exit_code"] == 0 for run in data["runs"])):
        data["status"] = "full_pass"
        return data, 0
    if executor and any(run["exit_code"] == 125 for run in data["runs"]):
        return refuse("executor_inconclusive")
    if code == 1:
        data["status"] = "failed"
        return data, 1
    return refuse("inconclusive")


def add_parser(sub, seconds):
    p = sub.add_parser("commit-gate", help="fresh full-test gate for exact committed candidate in trusted CI")
    p.add_argument("--repo", default=".")
    p.add_argument("--candidate", required=True, help="exact tested commit ID from trusted CI")
    p.add_argument("--policy", required=True, help="external independently controlled policy")
    p.add_argument("--expect-policy", required=True, help="SHA-256 of reviewed policy bytes")
    p.add_argument("--subject", help="trusted repository identity for later attestation")
    p.add_argument("--run-id", help="trusted unique CI execution identity for later attestation")
    p.add_argument("--repeat", type=int, choices=(1, 2, 3), default=1)
    p.add_argument("--timeout", type=seconds, default=600)
    p.add_argument("--plan", action="store_true", help="preview only; exits 2, never a successful CI gate")
    p.add_argument("--report", help="new report outside the source")
