"""Observed pytest test impact: bounded, pinned baseline evidence, never acceptance."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path

from .gitutil import stat_change_ns

MAX_REPORT = 32 * 1024 * 1024
MAX_INVENTORY = 4 * 1024 * 1024
MAX_TESTS = 100000
MAX_REFS = 2000000
SHA = re.compile(r"[0-9a-f]{64}")
OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
PHASES = {"setup", "run", "teardown"}


def _pairs(items):
    out = {}
    for key, value in items:
        if key in out:
            raise ValueError("duplicate evidence key")
        out[key] = value
    return out


def decode(raw, limit):
    if len(raw) > limit:
        raise ValueError("impact evidence exceeds byte budget")
    return json.loads(raw, object_pairs_hook=_pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("invalid JSON constant")))


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _path(value):
    if (not isinstance(value, str) or not value or len(value) > 4096
            or any(ord(c) < 32 or ord(c) == 127 or c in "\\:" for c in value)
            or any(p in {"", ".", ".."} or p.casefold() == ".git" for p in value.split("/"))):
        raise ValueError("expected repository-relative POSIX path")
    return value


def _test_id(value):
    if (not isinstance(value, str) or not value or len(value) > 4096
            or "::" not in value or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ValueError("invalid pytest node ID")
    _path(value.split("::", 1)[0])
    return value


def _inventory(raw, expected, base, coverage_raw):
    if not SHA.fullmatch(expected) or _sha(raw) != expected:
        raise ValueError("unapproved baseline manifest")
    data = decode(raw, MAX_INVENTORY)
    if (not isinstance(data, dict) or set(data) != {"schema", "base", "coverage_sha256", "tests"}
            or type(data["schema"]) is not int or data["schema"] != 1
            or not OID.fullmatch(base) or data["base"] != base
            or data["coverage_sha256"] != _sha(coverage_raw)):
        raise ValueError("baseline identity mismatch")
    tests = data["tests"]
    if not isinstance(tests, dict) or not 1 <= len(tests) <= MAX_TESTS:
        raise ValueError("invalid test inventory")
    for node, cost in tests.items():
        _test_id(node)
        if cost is not None and (type(cost) is not int or not 1 <= cost <= 86400000):
            raise ValueError("duration must be positive milliseconds or null")
    return tests


def analyze(coverage_raw, manifest_raw, expected_manifest, base, changes, blocked=(), max_tests=128):
    """Prioritize test IDs by observed baseline file contexts; never skip full acceptance."""
    if not 1 <= max_tests <= 512:
        raise ValueError("test output budget must be 1..512")
    tests = _inventory(manifest_raw, expected_manifest, base, coverage_raw)
    report = decode(coverage_raw, MAX_REPORT)
    if (not isinstance(report, dict) or not isinstance(report.get("meta"), dict)
            or report["meta"].get("show_contexts") is not True or not isinstance(report.get("files"), dict)):
        raise ValueError("coverage JSON must include measurement contexts")
    files = report["files"]
    if len(files) > MAX_TESTS:
        raise ValueError("coverage file budget exceeded")
    # Reject ambiguous path aliases rather than silently dropping observations.
    normalized = {}
    for name, info in files.items():
        path = _path(name)
        key = path.casefold()
        if key in normalized:
            raise ValueError("ambiguous coverage paths")
        normalized[key] = (path, info)
    scores = {}
    reasons = set()
    blocked = set(blocked)
    changes = sorted(changes)
    if len(changes) > 10000:
        raise ValueError("changed path budget exceeded")
    if not changes:
        reasons.add("no_changes")
    refs = 0
    for path, kind in changes:
        _path(path)
        if kind not in {"changed", "deleted", "added"}:
            raise ValueError("unsupported change kind")
        if path in blocked:
            reasons.add("protected_or_global_input")
        if kind == "deleted":
            reasons.add("deleted_path")
        pair = normalized.get(path.casefold())
        if pair is None or pair[0] != path or kind == "added":
            reasons.add("unobserved_or_added_path")
            continue
        info = pair[1]
        if not isinstance(info, dict) or not isinstance(info.get("contexts"), dict):
            reasons.add("missing_contexts")
            continue
        matched = set()
        for line, contexts in info["contexts"].items():
            if not line.isascii() or not line.isdecimal() or not isinstance(contexts, list):
                raise ValueError("invalid line contexts")
            refs += len(contexts)
            if refs > MAX_REFS:
                raise ValueError("coverage context budget exceeded")
            for context in contexts:
                if not isinstance(context, str):
                    raise ValueError("invalid measurement context")
                node, sep, phase = context.rpartition("|")
                if not sep or phase not in PHASES or node not in tests:
                    reasons.add("shared_or_unknown_context")
                else:
                    matched.add(node)
        if not matched:
            reasons.add("no_observed_tests")
        for node in matched:
            scores[node] = scores.get(node, 0) + 1
    order = sorted(scores, key=lambda node: (-scores[node], tests[node] is None, tests[node] or 0, node))
    chosen = order[:max_tests]
    if len(chosen) != len(order):
        reasons.add("output_budget")
    if not order:
        reasons.add("no_priority_candidates")
    # All results are advisory, even if no ambiguity was detected.
    return {"schema": 1, "base": base, "manifest_sha256": expected_manifest,
            "coverage_sha256": _sha(coverage_raw), "inventory_count": len(tests),
            "changed_path_count": len(changes), "observed_test_count": len(order),
            "priority_tests": chosen, "omitted_priority_count": len(order) - len(chosen),
            "fallback_reasons": sorted(reasons), "full_validation_required": True,
            "acceptance": "not_executed", "executed": False,
            "limitations": ["Observed baseline coverage is not dependency completeness or assertion strength.",
                            "New behavior, imports, fixtures, and external state may affect unobserved tests.",
                            "Priority is an early-feedback hint only; never use it to authorize merge."]}


def _stamp(st, change):
    return (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_nlink,
            st.st_mtime_ns, change, getattr(st, "st_file_attributes", 0) & 0x400)


def _read_external(root, path, limit):
    path = Path(path).absolute()
    st = path.lstat()
    if (path.resolve().is_relative_to(root) or not stat.S_ISREG(st.st_mode)
            or st.st_size > limit or st.st_nlink != 1 or getattr(st, "st_file_attributes", 0) & 0x400):
        raise ValueError("expected bounded external regular evidence file")
    before_change = stat_change_ns(st, path=path)
    before_stamp = _stamp(st, before_change)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError("evidence file changed or cannot be read safely") from exc
    try:
        opened = os.fstat(fd)
        if (_stamp(opened, stat_change_ns(opened, fd=fd)) != before_stamp
                or not stat.S_ISREG(opened.st_mode)):
            raise ValueError("evidence file changed")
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
        after_stamp = _stamp(after, stat_change_ns(after, fd=fd))
    finally:
        os.close(fd)
    if len(raw) != st.st_size or len(raw) > limit or after_stamp != before_stamp:
        raise ValueError("evidence file changed")
    return raw


def add_parser(sub):
    p = sub.add_parser("coverage-plan", help="prioritize pytest tests from pinned baseline coverage; no execution")
    p.add_argument("--repo", default=".")
    for field in ("candidate", "policy", "expect-policy", "coverage", "manifest", "expect-manifest"):
        p.add_argument("--" + field, required=True)
    p.add_argument("--max-tests", type=int, default=128)


def inspect(args, cancel=None):
    from .assurance import _load
    from .commit_delta import committed_delta
    from .gitutil import repo_root, _env
    from .policy import plan
    from .workflow import _redact
    if cancel is not None and cancel.is_set():
        raise KeyboardInterrupt
    root = repo_root(args.repo)
    policy, pin = _load(root, args.policy)
    if pin != args.expect_policy or not OID.fullmatch(args.candidate):
        raise ValueError("unapproved policy or candidate")
    changes = committed_delta(root, _env(), policy["base"], args.candidate)
    impact = plan(policy, changes)
    data = analyze(_read_external(root, args.coverage, MAX_REPORT),
                   _read_external(root, args.manifest, MAX_INVENTORY), args.expect_manifest,
                   policy["base"], changes, impact["protected"] + impact["global"], args.max_tests)
    if cancel is not None and cancel.is_set():
        raise KeyboardInterrupt
    data.update(candidate=args.candidate, policy_sha256=pin)
    return _redact(data)


def run(args):
    data = inspect(args)
    print(json.dumps(data, ensure_ascii=True, separators=(",", ":")))
    return 2  # planning can never satisfy a required validation check
