"""Repository adapter for advisory static inference."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path, PurePosixPath
import sys

from .engine import UsageError
from .gitutil import git, repo_root, stat_change_ns
from .inference import (MAX_FILES, MAX_BYTES, MAX_FILE_BYTES, python_graph,
                        dotnet_graph, owners, describe)
from .proof import _capture, _path, _relative
from .experiments import LIMIT
from .workspace import is_link
from .graph_cache import cached_graph
from .manifest_graph import is_typescript_manifest, typescript_graph, rust_graph

PROJECT_SUFFIXES = (".csproj", ".fsproj", ".vbproj")


def _roots(values):
    roots = values or [".", "src"]
    if len(roots) > 8 or len(set(roots)) != len(roots):
        raise UsageError("specify at most eight distinct source roots")
    for root in roots:
        if root != ".":
            _relative(root)
    return roots


def _read(root, name, remaining):
    path = _path(root, name)
    before = path.lstat()
    limit = min(MAX_FILE_BYTES, remaining)
    if (not stat.S_ISREG(before.st_mode) or before.st_size > limit
            or getattr(before, "st_file_attributes", 0) & 0x400):
        raise UsageError("inference requires regular files within the byte budget")
    before_change = stat_change_ns(before, path=path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise UsageError("inference input changed during reading") from exc
    try:
        opened = os.fstat(fd)
        if ((opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                or not stat.S_ISREG(opened.st_mode) or opened.st_size != before.st_size):
            raise UsageError("inference input changed during reading")
        chunks = []
        remaining_bytes = limit + 1
        while remaining_bytes > 0:
            chunk = os.read(fd, min(remaining_bytes, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            remaining_bytes -= len(chunk)
        raw = b"".join(chunks)
        after = os.fstat(fd)
        after_change = stat_change_ns(after, fd=fd)
    finally:
        os.close(fd)
    stamp = lambda st, change: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, change, st.st_mode)
    if (len(raw) > limit or len(raw) != before.st_size
            or stamp(before, before_change) != stamp(after, after_change)):
        raise UsageError("inference input changed during reading")
    return raw


def _cancelled(cancel):
    if cancel is not None and cancel.is_set():
        raise UsageError("inference cancelled")


def infer(repo, language, source_roots=None, include_graph=False, cancel=None, cache_dir=None):
    if language not in {"python", "dotnet", "typescript", "rust"}:
        raise UsageError("language must be python, dotnet, typescript or rust")
    if language != "python" and source_roots:
        raise UsageError("source roots apply only to Python")
    roots = _roots(source_roots) if language == "python" else []
    root = repo_root(repo)
    if language == "rust" and sys.version_info < (3, 11):
        raise UsageError("Rust inference requires Python 3.11+")
    if cache_dir is not None:
        directory = Path(cache_dir).absolute()
        if is_link(directory) or not directory.is_dir() or directory.resolve().is_relative_to(root):
            raise UsageError("cache requires an existing non-linked directory outside the source")
        cache_dir = directory.resolve()
    _cancelled(cancel)
    snapshot = _capture(root, LIMIT)
    tracked = {p for p in git(["ls-files", "-z"], root).split("\0") if p}
    changed = {e.path for e in snapshot.entries}
    deleted = {e.path for e in snapshot.entries if e.kind == "deleted"}
    def matches(path):
        if language == "typescript":
            return is_typescript_manifest(path)
        if language == "rust":
            return PurePosixPath(path).name == "Cargo.toml"
        return path.lower().endswith((".py",) if language == "python" else PROJECT_SUFFIXES)
    paths = sorted(p for p in (tracked | changed) - deleted if matches(p))
    if len(paths) > MAX_FILES:
        raise UsageError("inference file budget exceeded")
    files, remaining = {}, MAX_BYTES
    for name in paths:
        _cancelled(cancel)
        files[name] = _read(root, name, remaining)
        remaining -= len(files[name])
    _cancelled(cancel)
    def build():
        if language == "python":
            return python_graph(files, roots)
        return {"dotnet": dotnet_graph, "typescript": typescript_graph, "rust": rust_graph}[language](files)
    graph, cache = cached_graph(cache_dir, files, language, roots, build,
                                incremental_python=(language == "python"))
    if language == "python":
        direct, unknown, ambiguous = changed & files.keys(), changed - files.keys(), []
    else:
        direct, unknown, ambiguous = owners(files, changed - deleted, graph.linked_inputs)
        unknown = set(unknown) | deleted
    data = describe(graph, direct, unknown, ambiguous, include_graph)
    if language == "python":
        data["affected_test_path_hints"] = [
            p for p in data["affected"] if PurePosixPath(p).name.startswith("test_")
            or p.endswith("_test.py") or any(part in {"test", "tests"} for part in PurePosixPath(p).parts[:-1])]
    elif language == "dotnet":
        data["linked_input_count"] = sum(map(len, graph.linked_inputs.values()))
        if include_graph:
            data["linked_inputs"] = {p: sorted(v) for p, v in graph.linked_inputs.items()}
        data["changed_shared_build_inputs"] = sorted(p for p in changed
            if p.lower().endswith((".props", ".targets", ".sln", ".slnx"))
            or PurePosixPath(p).name.lower() in {"global.json", "nuget.config", "packages.lock.json"})
    _cancelled(cancel)
    if _capture(root, LIMIT) != snapshot:
        raise UsageError("source snapshot changed during inference; discard the graph")
    data.update(schema=1, language=language, source_head=snapshot.head,
                snapshot_sha256=snapshot.fingerprint, source_roots=roots,
                scanned_bytes=MAX_BYTES - remaining, source_unchanged=True, graph_cache=cache,
                deleted_paths=sorted(deleted),
                limitations=["Static graph only; dynamic dependencies and external inputs are not complete.",
                             "No project commands ran, no tests selected for acceptance, no proof-cache hit.",
                             "Source stability covers the captured working snapshot, not all host state."])
    return data


def add_parser(sub):
    p = sub.add_parser("infer", help="discover advisory static Python or .NET dependency impact")
    p.add_argument("--repo", default=".")
    p.add_argument("--language", required=True, choices=("python", "dotnet", "typescript", "rust"))
    p.add_argument("--source-root", action="append", default=[])
    p.add_argument("--graph", action="store_true", help="include static adjacency lists")
    p.add_argument("--cache-dir", help="existing external directory for one bounded advisory graph cache slot")


def run(args):
    from .workflow import _redact
    data = infer(args.repo, args.language, args.source_root, args.graph, cache_dir=args.cache_dir)
    print(json.dumps(_redact(data), indent=2, ensure_ascii=True))
    return 0
