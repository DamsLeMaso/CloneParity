"""Shared private seed for explicitly parallel advisory component validation."""
from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

from .batch_scheduler import run_waves
from .engine import UsageError
from .gitutil import GitError, remove_tree, without_git_locals
from .proof import _capture, _execute, _make_checkout, _overlay, _private_seed


def validate_batch(root, snapshot, commands, setup, repeat, timeout, jobs, policy_stable,
                   cancel=None):
    """Each run has independent objects and a fresh working tree.

    Only the seed is shared. Commands/setup must be trusted, independent,
    and free of shared mutable external inputs. Never returns full acceptance.
    """
    if not 1 <= len(commands) <= 128 or repeat not in (1, 2, 3):
        raise UsageError("invalid batch size")
    if type(jobs) is not int or not 1 <= jobs <= 4:
        raise UsageError("invalid batch job count")
    start = time.monotonic()
    work = Path(tempfile.mkdtemp(prefix="cp-batch-")).resolve()
    if work.is_relative_to(root):
        work.rmdir()
        raise UsageError("batch temporary directory must be outside source")
    tasks = [(i, n) for i in range(len(commands)) for n in range(repeat)]
    data = {"jobs": jobs, "planned_runs": len(tasks), "completed_runs": 0,
            "seed_count": 0, "source_unchanged": False, "cleanup_ok": False,
            "proofs": [], "status": "inconclusive"}
    env = without_git_locals(dict(os.environ))
    for key in list(env):
        if key.upper() in {"PWD", "OLDPWD"}:
            env.pop(key)
    env["CLONEPARITY"] = "1"

    def stable():
        try:
            return _capture(root, 512 * 1024 * 1024) == snapshot and policy_stable()
        except (OSError, RuntimeError, ValueError, GitError, UsageError):
            return False

    def execute(task, stop):
        i, n = task
        dest = work / f"checkout-{i}-{n}"
        log = work / f"log-{i}-{n}"
        log.mkdir()
        result = {"status": "inconclusive", "exit_code": None, "seconds": None}
        try:
            method = _make_checkout(seed, dest, snapshot.head, True)
            _overlay(root, dest, snapshot)
            outcome = _execute(commands[i], setup, dest, env, timeout, log, cancel=stop)
            result = {"status": outcome["status"], "exit_code": outcome["exit_code"],
                      "seconds": outcome["duration_seconds"], "checkout": method}
        except (OSError, ValueError, GitError, UsageError):
            # Infrastructure problems cannot be ordinary test failures.
            pass
        finally:
            checkout_ok = remove_tree(dest)
            log_ok = remove_tree(log)
            result["cleanup_ok"] = checkout_ok and log_ok
        return i, n, result

    try:
        if stable():
            seed = _private_seed(root, work, snapshot.head)
            data["seed_count"] = 1
            results, complete = run_waves(tasks, jobs, execute, stable, cancel)
            data["completed_runs"] = len(results)
            data["source_unchanged"] = stable()
            for i in range(len(commands)):
                runs = [r for index, _, r in results if index == i]
                states = {r["status"] for r in runs}
                clean = len(runs) == repeat and all(r["cleanup_ok"] for r in runs)
                status = next(iter(states)) if clean and len(states) == 1 else "inconclusive"
                data["proofs"].append({"snapshot": snapshot.fingerprint, "status": status,
                                      "cleanup_ok": clean, "source_unchanged": data["source_unchanged"],
                                      "runs": runs})
            if complete and data["source_unchanged"] and len(results) == len(tasks):
                statuses = {p["status"] for p in data["proofs"]}
                if statuses == {"passed"}:
                    data["status"] = "partial_pass"
                elif "inconclusive" not in statuses and "failed" in statuses:
                    data["status"] = "failed"
    finally:
        data["cleanup_ok"] = remove_tree(work)
        data["total_seconds"] = round(time.monotonic() - start, 6)
        if not data["cleanup_ok"]:
            data["status"] = "inconclusive"
    return data
