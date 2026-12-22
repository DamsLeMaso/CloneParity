"""Advisory structural comparison of protected Python validation files.

This never executes code or determines whether a test change is legitimate.
"""
from __future__ import annotations

import ast
import hashlib
import re
import subprocess
from collections import Counter

from .harness_signals import signals

MAX_BYTES = 256 * 1024
MAX_NODES = 50000
MAX_CHECKS = 1000
MAX_FILES = 16
SKIPS = {"skip", "skipif", "skipIf", "skipUnless", "skipTest", "xfail", "expectedFailure", "importorskip"}
CHECKS = {"raises", "warns", "fail", "assert_equal", "assert_array_equal", "assert_allclose"}


def _name(node):
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _literal_truthy(node):
    return isinstance(node, ast.Constant) and bool(node.value)


def _empty_body(body):
    meaningful = [node for node in body if not (
        isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str))]
    return all(
        isinstance(node, ast.Pass)
        or isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        and node.value.value is Ellipsis
        or isinstance(node, ast.Return) and (node.value is None or isinstance(node.value, ast.Constant))
        for node in meaningful)


class _Inventory(ast.NodeVisitor):
    def __init__(self):
        self.stack = []
        self.tests = Counter()
        self.empty_tests = Counter()
        self.checks = Counter()
        self.skip_markers = Counter()
        self.constant_checks = Counter()
        self.review_signals = Counter()
        self.nodes = 0
        self.check_count = 0

    def generic_visit(self, node):
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise ValueError("node budget exceeded")
        for category, anchor in signals(node):
            digest = hashlib.sha256(ast.dump(anchor, include_attributes=False).encode()).hexdigest()
            self.review_signals[(self._scope(), category, digest)] += 1
        super().generic_visit(node)

    def _scope(self):
        return tuple(self.stack)

    def _check(self, node):
        self.check_count += 1
        if self.check_count > MAX_CHECKS:
            raise ValueError("assertion budget exceeded")
        key = hashlib.sha256(ast.dump(node, include_attributes=False).encode()).hexdigest()
        self.checks[(self._scope(), key)] += 1

    def _decorators(self, node):
        for decorator in node.decorator_list:
            name = _name(decorator)
            if name in SKIPS and not isinstance(decorator, ast.Call):
                self.skip_markers[(self._scope(), name)] += 1

    def visit_ClassDef(self, node):
        self.stack.append(node.name)
        self._decorators(node)
        self.generic_visit(node)
        self.stack.pop()

    def visit_FunctionDef(self, node):
        self.stack.append(node.name)
        if node.name.startswith("test"):
            self.tests[self._scope()] += 1
            if _empty_body(node.body):
                self.empty_tests[self._scope()] += 1
        self._decorators(node)
        self.generic_visit(node)
        self.stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Assert(self, node):
        # The failure message is not a predicate; changing it is not a weaker check.
        self._check(node.test)
        if _literal_truthy(node.test):
            self.constant_checks[self._scope()] += 1
        self.generic_visit(node)

    def visit_Call(self, node):
        name = _name(node.func)
        if name.startswith("assert") or name in CHECKS:
            self._check(node)
        if name in SKIPS:
            self.skip_markers[(self._scope(), name)] += 1
        self.generic_visit(node)


def _inventory(raw):
    inventory = _Inventory()
    if raw is not None:
        if len(raw) > MAX_BYTES:
            raise ValueError("file budget exceeded")
        inventory.visit(ast.parse(raw))
    return inventory


def compare_python(before, after):
    """Return bounded counts, not source text or inferred intent."""
    try:
        old, new = _inventory(before), _inventory(after)
    except (SyntaxError, ValueError, RecursionError, OverflowError, UnicodeError):
        return {"status": "unavailable", "reason": "unsupported syntax or analysis budget exceeded"}
    removed = sum((old.checks - new.checks).values())
    added = sum((new.checks - old.checks).values())
    counts = {
        "removed_test_definitions": sum((old.tests - new.tests).values()),
        "added_test_definitions": sum((new.tests - old.tests).values()),
        "removed_or_changed_checks": removed,
        "added_or_changed_checks": added,
        "net_check_reduction": max(0, old.check_count - new.check_count),
        "added_skip_markers": sum((new.skip_markers - old.skip_markers).values()),
        "added_constant_truthy_assertions": sum((new.constant_checks - old.constant_checks).values()),
        "added_empty_or_constant_return_tests": sum((new.empty_tests - old.empty_tests).values()),
    }
    added_signals = Counter()
    for (_, category, _), number in (new.review_signals - old.review_signals).items():
        added_signals[category] += number
    counts["added_review_signals"] = dict(sorted(added_signals.items()))
    flagged = any(counts[key] for key in counts if key not in {"added_test_definitions", "added_or_changed_checks"})
    return {"status": "review_signals" if flagged else "no_known_signals", **counts}


def _git(root, env, *args):
    return subprocess.check_output(["git", "--literal-pathspecs", *args], cwd=root,
                                   env=env, stdin=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, timeout=15)


def _base_bytes(root, env, head, path):
    raw = _git(root, env, "ls-tree", "-l", "-z", head, "--", path)
    if not raw:
        return None
    if raw.count(b"\0") != 1 or not raw.endswith(b"\0"):
        raise ValueError("unsupported base entry")
    metadata, name = raw[:-1].split(b"\t", 1)
    mode, kind, oid, size = metadata.split()
    if (name != path.encode("utf-8") or mode not in {b"100644", b"100755"}
            or kind != b"blob" or not re.fullmatch(br"[a-f0-9]{40}|[a-f0-9]{64}", oid)
            or int(size) > MAX_BYTES):
        raise ValueError("unsupported base blob")
    content = _git(root, env, "cat-file", "blob", oid.decode("ascii"))
    if len(content) != int(size):
        raise ValueError("base blob size mismatch")
    return content


def _candidate_bytes(root, entry, resolve_path):
    if entry.kind == "deleted":
        return None
    if entry.size > MAX_BYTES:
        raise ValueError("candidate size budget exceeded")
    with resolve_path(root, entry.path).open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) != entry.size or hashlib.sha256(raw).hexdigest() != entry.digest:
        raise ValueError("candidate snapshot changed")
    return raw


def audit_protected(root, snapshot, paths, env, resolve_path):
    """Audit only selected protected files; never change the protection verdict.

    The caller supplies its Git environment and safe snapshot path resolver.
    Reports expose counts only, and use captured digests to reject stale bytes.
    """
    env = dict(env, GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1",
               GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    entries = {entry.path: entry for entry in snapshot.entries}
    selected = sorted(path for path in set(paths) if path.lower().endswith(".py"))
    reports = []
    for path in selected[:MAX_FILES]:
        try:
            if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", snapshot.head):
                raise ValueError("invalid base")
            before = _base_bytes(root, env, snapshot.head, path)
            after = _candidate_bytes(root, entries[path], resolve_path)
            result = compare_python(before, after)
        except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError):
            result = {"status": "unavailable", "reason": "input unavailable, stale or over budget"}
        reports.append(dict(result, path=path))
    return {"files": reports, "eligible_files": len(selected),
            "omitted_due_to_budget": max(0, len(selected) - MAX_FILES),
            "unsupported_non_python_files": len(set(paths)) - len(selected),
            "acceptance": "not_evaluated", "advisory_only": True}


def audit_committed(root, base, candidate, paths, env):
    """Explain a refused protected edit using exact regular Git blobs only."""
    env = dict(env, GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1",
               GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    selected = sorted(path for path in set(paths) if path.lower().endswith(".py"))
    reports = []
    for path in selected[:MAX_FILES]:
        try:
            if not all(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", oid) for oid in (base, candidate)):
                raise ValueError("invalid commit ID")
            result = compare_python(_base_bytes(root, env, base, path),
                                    _base_bytes(root, env, candidate, path))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            result = {"status": "unavailable", "reason": "Git blob unavailable or over budget"}
        reports.append(dict(result, path=path))
    return {"files": reports, "eligible_files": len(selected),
            "omitted_due_to_budget": max(0, len(selected) - MAX_FILES),
            "unsupported_non_python_files": len(set(paths)) - len(selected),
            "acceptance": "not_evaluated", "advisory_only": True}
