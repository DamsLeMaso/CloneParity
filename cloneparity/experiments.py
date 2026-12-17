"""Independent, bounded experiments sharing only a private Git seed."""
from __future__ import annotations

import os
import statistics
import tempfile
from dataclasses import replace
from pathlib import Path

from .engine import UsageError
from .gitutil import remove_tree, without_git_locals
from .proof import _capture, _execute, _make_checkout, _overlay, _private_seed
from .reduce import ddmin

LIMIT = 512 * 1024 * 1024


class ExperimentLimit(Exception):
    pass


class Inconclusive(Exception):
    pass


class Session:
    def __init__(self, root, snapshot, command, setup, timeout, budget, collect_resources=False):
        self.root, self.snapshot = root, snapshot
        self.command, self.setup, self.timeout = command, setup, timeout
        self.budget = budget
        self.collect_resources = collect_resources
        self.runs = []
        self.cleanup_ok = False
        self.source_unchanged = None
        self.env = without_git_locals(dict(os.environ))
        for key in list(self.env):
            if key.upper() in {"PWD", "OLDPWD"}:
                self.env.pop(key)
        self.env["CLONEPARITY"] = "1"

    def __enter__(self):
        self.work = Path(tempfile.mkdtemp(prefix="cp-experiment-")).resolve()
        if self.work.is_relative_to(self.root):
            self.work.rmdir()
            raise UsageError("temporary experiment directory must be outside source")
        try:
            self.seed = _private_seed(self.root, self.work, self.snapshot.head)
        except BaseException:
            remove_tree(self.work)
            raise
        return self

    def stable(self):
        try:
            return _capture(self.root, LIMIT) == self.snapshot
        except (OSError, RuntimeError, ValueError):
            return False

    def __exit__(self, typ, value, tb):
        try:
            self.source_unchanged = self.stable()
        finally:
            self.cleanup_ok = remove_tree(self.work)
        return False

    def run(self, paths, label):
        if len(self.runs) >= self.budget:
            raise ExperimentLimit()
        if not self.stable():
            raise Inconclusive("source changed")
        subset = replace(self.snapshot, entries=tuple(e for e in self.snapshot.entries if e.path in paths))
        if len(subset.entries) != len(paths):
            raise UsageError("unknown experiment path")
        dest = self.work / "checkout"
        log = self.work / "logs"
        log.mkdir()
        try:
            method = _make_checkout(self.seed, dest, self.snapshot.head, True)
            _overlay(self.root, dest, subset)
            if not self.stable():
                raise Inconclusive("source changed before command")
            outcome = _execute(self.command, self.setup, dest, self.env, self.timeout, log,
                               collect_resources=self.collect_resources)
            # Do not keep full output in every experiment report.
            self.runs.append({"label": label, "path_count": len(paths), "snapshot": subset.fingerprint,
                              "status": outcome["status"], "exit_code": outcome["exit_code"],
                              "command_seconds": outcome["command_duration_seconds"],
                              "checkout": method, "resources": outcome["resources"]})
            if not self.stable():
                raise Inconclusive("source changed after command")
            return outcome
        finally:
            if not remove_tree(dest) or not remove_tree(log):
                raise Inconclusive("experiment cleanup failed")


def regression(session, paths, repeat=2, marker=None):
    """1-minimal failure-inducing path set, only if fresh confirmation succeeds."""
    paths = tuple(sorted(paths))
    best = None
    memo = {}
    signature = None
    result = {"status": "inconclusive", "minimal_paths": None, "suspected_paths": None,
              "reason": None, "failure_exit_code": None, "memo_hits": 0}
    def classify(selected, label, fresh=False):
        nonlocal signature, best
        selected = tuple(sorted(selected))
        if not fresh and selected in memo:
            result["memo_hits"] += 1
            return memo[selected]
        states = []
        for _ in range(repeat):
            o = session.run(set(selected), label)
            if o["status"] == "passed":
                states.append("pass")
            elif o["status"] == "failed" and (marker is None or marker in o["output_tail"]):
                if signature is None:
                    signature = o["exit_code"]
                states.append("fail" if o["exit_code"] == signature else "other")
            else:
                states.append("other")
        if len(set(states)) != 1 or states[0] == "other":
            raise Inconclusive("mixed outcomes, different failure or infrastructure problem")
        failed = states[0] == "fail"
        if failed and (best is None or len(selected) < len(best)):
            best = selected
        memo[selected] = failed
        return failed
    try:
        if not paths:
            raise Inconclusive("no working changes")
        if classify((), "baseline", True):
            raise Inconclusive("baseline already fails")
        if not classify(paths, "candidate", True):
            raise Inconclusive("candidate does not reproduce a regression")
        result["failure_exit_code"] = signature
        selected = ddmin(paths, lambda p: classify(p, "reduce"))
        if not classify(selected, "confirm_subset", True):
            raise Inconclusive("final subset did not reproduce")
        for path in selected:
            if classify([p for p in selected if p != path], "confirm_removal", True):
                raise Inconclusive("subset was not 1-minimal on fresh confirmation")
        result["status"] = "confirmed_1_minimal"
        result["minimal_paths"] = sorted(selected)
    except ExperimentLimit:
        result["reason"] = "experiment budget exhausted"
    except Inconclusive as exc:
        result["reason"] = str(exc)
    if result["status"] != "confirmed_1_minimal" and best:
        result["suspected_paths"] = list(best)
    return result


def compare_pairs(pairs, threshold_percent, min_seconds):
    """Conservative paired wall-time classification; not a significance test."""
    ratios = []
    for base, candidate in pairs:
        if min(base, candidate) < min_seconds:
            return {"status": "inconclusive", "reason": "command too short; benchmark a larger workload",
                    "pair_changes_percent": []}
        ratios.append(100 * (candidate / base - 1))
    median = statistics.median(ratios)
    mad = statistics.median(abs(r - median) for r in ratios)
    if all(r > threshold_percent for r in ratios):
        status = "observed_slowdown"
    elif all(r < -threshold_percent for r in ratios):
        status = "observed_speedup"
    elif all(abs(r) <= threshold_percent for r in ratios):
        status = "within_threshold"
    else:
        status = "inconclusive"
    return {"status": status, "median_change_percent": median, "mad_percent": mad,
            "pair_changes_percent": ratios,
            "baseline_median_seconds": statistics.median(p[0] for p in pairs),
            "candidate_median_seconds": statistics.median(p[1] for p in pairs)}


def resource_comparison(samples, threshold_percent):
    if not samples or any(not x or not y for x, y in samples):
        return {"status": "inconclusive", "reason": "resource counters unavailable"}
    scopes = {(v.get("scope"), v.get("memory_kind")) for pair in samples for v in pair}
    if len(scopes) != 1 or None in next(iter(scopes)):
        return {"status": "inconclusive", "reason": "resource counter scopes differ"}
    scope, kind = next(iter(scopes))
    cpu = compare_pairs([(x["cpu_seconds"], y["cpu_seconds"]) for x, y in samples],
                        threshold_percent, .001)
    memory = compare_pairs([(x["peak_memory_bytes"], y["peak_memory_bytes"]) for x, y in samples],
                           threshold_percent, 1)
    # The generic comparison reports numeric values using seconds labels.
    for field in ("baseline", "candidate"):
        key = field + "_median_seconds"
        if key in memory:
            memory[field + "_median_bytes"] = memory.pop(key)
    states = {cpu["status"], memory["status"]}
    status = ("observed_slowdown" if "observed_slowdown" in states else
              "inconclusive" if "inconclusive" in states else "within_threshold")
    return {"status": status, "scope": scope, "memory_kind": kind,
            "cpu": cpu, "memory": memory}


def performance(session, paths, pairs, threshold_percent, min_seconds, warmup=1,
                resource_threshold_percent=10):
    samples = []
    resource_samples = []
    try:
        for i in range(warmup + pairs):
            times = {}
            counters = {}
            # Alternate execution order to mitigate systematic warm-cache bias.
            order = ("head", "candidate") if i % 2 == 0 else ("candidate", "head")
            for label in order:
                outcome = session.run(set(paths) if label == "candidate" else set(),
                                      ("warmup_" if i < warmup else "") + label)
                if outcome["status"] != "passed" or outcome["command_duration_seconds"] is None:
                    raise Inconclusive("both snapshots must pass the benchmark command")
                times[label] = outcome["command_duration_seconds"]
                counters[label] = outcome.get("resources")
            if i >= warmup:
                samples.append((times["head"], times["candidate"]))
                resource_samples.append((counters["head"], counters["candidate"]))
    except (ExperimentLimit, Inconclusive) as exc:
        return {"status": "inconclusive", "reason": str(exc) or "experiment budget exhausted",
                "pairs_seconds": samples}
    return dict(compare_pairs(samples, threshold_percent, min_seconds), pairs_seconds=samples,
                resource_comparison=resource_comparison(resource_samples, resource_threshold_percent))
