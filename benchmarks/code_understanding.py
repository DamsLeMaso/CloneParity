"""Reproducible local benchmark for the code-understanding engine.

Generates synthetic multi-language Git repositories of 500, 1000 and 2000
files with planted lookup tasks (query -> target symbol/file/answer marker),
then compares three deterministic local strategies under identical
conditions and several interleaved repetitions:

A. No CloneParity: grep-like scan over all files, then read the top files.
B. Current CloneParity: grep-like scan, read top files, expand direct
   dependencies from ``cloneparity infer --language python --graph`` for
   Python targets.
C. New engine: progressive ``search`` (signature) then ``symbol`` (code),
   with hybrid ranking (weighted or RRF), token budget and dedupe ledger.

No LLM provider is used or claimed: this measures retrieval cost, tool calls,
files consulted, relevance, time, CPU and memory deterministically. Token
counts use the engine's documented estimator ``ceil(chars / 4)``.

    python benchmarks/code_understanding.py [--sizes 500 1000 2000]
        [--tasks 12] [--repeats 3] [--json FILE] [--markdown FILE]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cloneparity.codeindex import build_index, clear_caches  # noqa: E402
from cloneparity.codesearch import get_retriever  # noqa: E402
from cloneparity.infer_workflow import infer  # noqa: E402

WORDS = [
    "quasar", "ledger", "nebula", "cobalt", "harbor", "zephyr", "matrix",
    "quartz", "velvet", "cinder", "prism", "tundra", "falcon", "orbit",
    "ember", "saffron", "monarch", "canyon", "beacon", "summit", "willow",
    "granite", "marble", "spruce", "copper", "indigo", "meadow", "glacier",
]
COMMON = ["request", "handler", "service", "payload", "cache", "token",
          "queue", "worker", "state", "result", "value", "process"]


def _token(rng: random.Random) -> str:
    return f"{rng.choice(WORDS)}{rng.randrange(100, 999)}"


def _python_module(i: int, rng: random.Random, unique: str, dep: str | None,
                   answer: str) -> str:
    name = f"handle_{unique}"
    body = [
        '"""Service module for synthetic benchmark tasks."""',
        "from __future__ import annotations",
    ]
    if dep:
        body.append(f"from services.{dep} import handler")
    body += [
        "",
        f"COMMON_WORDS = {COMMON!r}",
        "",
        f"def _normalize(request):",
        "    value = request.get('value', 0)",
        "    return value + 1",
        "",
        f"def {name}(request, context=None):",
        f'    """Handle {unique} request and return its answer marker."""',
        "    normalized = _normalize(request)",
        f'    answer = "{answer}"',
        "    if context:",
        "        context.setdefault('seen', []).append(normalized)",
    ]
    if dep:
        body.append("        context.setdefault('dep', handler.COMMON_WORDS)")
    body += [
        "    return answer",
        "",
        f"def describe_{unique}():",
        f'    return "{unique} service description"',
        "",
    ]
    for j in range(8):
        body += [
            f"def helper_{i}_{j}(request, state=None):",
            f'    """Process request payload {j} for the service worker."""',
            "    value = request.get('value', 0) + " + str(j) + "",
            "    if state is not None:",
            "        state['queue'] = state.get('queue', 0) + value",
            "    return value * 2 + len(str(request))",
            "",
        ]
    return "\n".join(body)


def _typescript_module(i: int, unique: str, answer: str) -> str:
    return "\n".join([
        'import { helper } from "./shared";',
        "export interface Payload { value: number; }",
        f"export function handle_{unique}(request: Payload): string {{",
        f'  // Handle {unique} request and return its answer marker.',
        "  const normalized = helper(request.value);",
        f'  const answer = "{answer}";',
        "  return normalized > 0 ? answer : answer;",
        "}",
        f"export class Service_{unique} {{",
        "  run(request: Payload): string {",
        f"    return handle_{unique}(request);",
        "  }",
        "}",
        *[line for j in range(6) for line in (
            f"export function helper_{i}_{j}(request: Payload): number {{",
            f"  // Process request payload {j} for the service worker.",
            "  const value = request.value + " + str(j) + ";",
            "  return value * 2 + request.value;",
            "}",
        )],
        "",
    ])


def _rust_module(i: int, unique: str, answer: str) -> str:
    return "\n".join([
        f"pub struct Service_{unique} {{ pub value: i32 }}",
        f"pub fn handle_{unique}(request: Service_{unique}) -> &'static str {{",
        f'    // Handle {unique} request and return its answer marker.',
        "    let normalized = request.value + 1;",
        f'    let answer = "{answer}";',
        "    if normalized > 0 { answer } else { answer }",
        "}",
        f"pub fn describe_{unique}() -> &'static str {{",
        f'    "{unique} service description"',
        "}",
        *[line for j in range(6) for line in (
            f"pub fn helper_{i}_{j}(request: Service_{unique}) -> i32 {{",
            f"    // Process request payload {j} for the service worker.",
            "    let value = request.value + " + str(j) + ";",
            "    value * 2 + 1",
            "}",
        )],
        "",
    ])


def _go_module(i: int, unique: str, answer: str) -> str:
    return "\n".join([
        "package main",
        "",
        f"type Service_{unique} struct {{ Value int }}",
        f"func handle_{unique}(request Service_{unique}) string {{",
        f"    // Handle {unique} request and return its answer marker.",
        "    normalized := request.Value + 1",
        f'    answer := "{answer}"',
        "    if normalized > 0 { return answer }",
        "    return answer",
        "}",
        *[line for j in range(6) for line in (
            f"func helper_{i}_{j}(request Service_{unique}) int {{",
            f"    // Process request payload {j} for the service worker.",
            "    value := request.Value + " + str(j),
            "    return value * 2 + 1",
            "}",
        )],
        "",
    ])


def generate_repo(root: Path, size: int, task_count: int, seed: int = 7):
    """Create a deterministic repository of ``size`` files and tasks."""
    rng = random.Random(seed + size)
    used_tokens: set[str] = set()

    def new_unique() -> str:
        while True:
            value = _token(rng)
            if value not in used_tokens:
                used_tokens.add(value)
                return value

    files: list[tuple[str, str, str]] = []  # path, language, content
    task_pool = []
    # Distribution: 72% Python, 10% TS, 9% Rust, 9% Go.
    n_py = int(size * 0.72)
    n_ts = int(size * 0.10)
    n_rs = int(size * 0.09)
    n_go = size - n_py - n_ts - n_rs
    python_paths = [f"services/svc_{i:04d}/handler.py" for i in range(n_py)]
    for i in range(n_py):
        unique = new_unique()
        answer = f"ANSWER-{size}-{i}-{unique}"
        dep = None
        if i > 0 and i % 3 == 0:
            dep = f"svc_{i - 1:04d}"
        content = _python_module(i, rng, unique, dep, answer)
        if i > 0 and i % 11 == 0:
            # Distractor: a neighbouring module mentions the unique token.
            pass
        files.append((python_paths[i], "python", content))
        if i % 7 == 0:
            init_path = f"services/svc_{i:04d}/__init__.py"
            # Counted separately below to keep the target file count exact.
        task_pool.append({
            "query": f"where is {unique} request handled and what answer marker does it return",
            "terms": [unique, "request", "handled", "answer", "marker", "return"],
            "unique": unique,
            "path": python_paths[i],
            "symbol": f"handle_{unique}",
            "answer": answer,
            "language": "python",
        })
    # Noisy cross-references: half of the Python targets are mentioned
    # repeatedly in another module's comments. BM25 alone can rank the
    # reference above the definition; symbol and graph signals should recover
    # the defining file.
    for i in range(0, n_py, 2):
        target_unique = task_pool[i]["unique"]
        j = (i * 7 + 3) % n_py
        if j == i:
            j = (j + 1) % n_py
        path, lang, content = files[j]
        noise = (
            'CROSS_REFERENCE = """\n'
            + "\n".join(f"{target_unique} request handler answer marker"
                         for _ in range(40))
            + '\n"""\n'
        )
        files[j] = (path, lang, content + noise)

    offset = n_py
    for i in range(n_ts):
        unique = new_unique()
        answer = f"ANSWER-TS-{size}-{i}-{unique}"
        path = f"web/mod_{i:04d}/index.ts"
        files.append((path, "typescript", _typescript_module(i, unique, answer)))
        task_pool.append({
            "query": f"where is {unique} request handled and what answer marker does it return",
            "terms": [unique, "request", "handled", "answer", "marker", "return"], "unique": unique, "path": path,
            "symbol": f"handle_{unique}", "answer": answer, "language": "typescript",
        })
    offset += n_ts
    for i in range(n_rs):
        unique = new_unique()
        answer = f"ANSWER-RS-{size}-{i}-{unique}"
        path = f"native/mod_{i:04d}/lib.rs"
        files.append((path, "rust", _rust_module(i, unique, answer)))
        task_pool.append({
            "query": f"where is {unique} request handled and what answer marker does it return",
            "terms": [unique, "request", "handled", "answer", "marker", "return"], "unique": unique, "path": path,
            "symbol": f"handle_{unique}", "answer": answer, "language": "rust",
        })
    offset += n_rs
    for i in range(n_go):
        unique = new_unique()
        answer = f"ANSWER-GO-{size}-{i}-{unique}"
        path = f"cmd/mod_{i:04d}/main.go"
        files.append((path, "go", _go_module(i, unique, answer)))
        task_pool.append({
            "query": f"where is {unique} request handled and what answer marker does it return",
            "terms": [unique, "request", "handled", "answer", "marker", "return"], "unique": unique, "path": path,
            "symbol": f"handle_{unique}", "answer": answer, "language": "go",
        })

    # Keep exactly `size` code files (plus repository metadata files).
    assert len(files) == size, (len(files), size)
    for rel, lang, content in files:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    # Python package markers are needed for `infer` to resolve relative imports;
    # they are tiny extra files, not part of the `size` code-file count.
    for i in range(n_py):
        if i % 3 == 0 or i % 3 == 1:
            marker = root / f"services/svc_{i:04d}/__init__.py"
            if not marker.exists():
                marker.write_text("", encoding="utf-8")
    (root / "services" / "__init__.py").write_text("", encoding="utf-8")
    (root / "README.md").write_text(
        "# Synthetic code-understanding benchmark\n\n"
        f"{size} generated source files across Python, TypeScript, Rust and Go.\n",
        encoding="utf-8",
    )
    # Deterministic task selection: spread across languages and files.
    selected = []
    by_lang: dict[str, list[dict]] = {}
    for task in task_pool:
        by_lang.setdefault(task["language"], []).append(task)
    quotas = {"python": max(1, round(task_count * 0.6)),
              "typescript": max(1, round(task_count * 0.15)),
              "rust": max(1, round(task_count * 0.15))}
    quotas["go"] = max(1, task_count - sum(quotas.values()))
    for lang, quota in quotas.items():
        bucket = by_lang.get(lang, [])
        step = max(1, len(bucket) // quota)
        selected.extend(bucket[::step][:quota])
    rng.shuffle(selected)
    return files, selected[:task_count]


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _init_git(root: Path) -> None:
    _git(root, "init", "-q")
    _git(root, "config", "user.name", "Benchmark")
    _git(root, "config", "user.email", "benchmark@example.invalid")
    _git(root, "config", "commit.gpgsign", "false")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "synthetic benchmark repository")


def _tokens(text: str) -> int:
    return math.ceil(len(text) / 4)


def _grep(root: Path, files: list[tuple[str, str, str]], query_terms: list[str]):
    """Simulate a bounded grep: return top matching lines and candidate paths."""
    hits: list[tuple[int, str, int, str]] = []
    for rel, _lang, content in files:
        lower = content.lower()
        score = sum(lower.count(term) for term in query_terms)
        if not score:
            continue
        for lineno, line in enumerate(content.splitlines(), 1):
            line_lower = line.lower()
            if any(term in line_lower for term in query_terms):
                hits.append((score, rel, lineno, line.strip()))
                break
    hits.sort(key=lambda item: (-item[0], item[1]))
    shown = hits[:20]
    text = "\n".join(f"{rel}:{lineno}: {line}" for _score, rel, lineno, line in shown)
    return shown, text


def strategy_a(root: Path, files: list[tuple[str, str, str]], task: dict,
               infer_deps=None, measure_memory: bool = False):
    """Naive grep + read top 3; if not found, narrow grep on the unique term."""
    start = time.perf_counter()
    cpu = time.process_time()
    if measure_memory:
        tracemalloc.start()
    shown, grep_text = _grep(root, files, task["terms"])
    tokens = _tokens(grep_text)
    calls = 1
    consulted: list[str] = []
    found = False
    target_rank = None
    for _score, rel, _lineno, _line in shown[:3]:
        if rel in consulted:
            continue
        content = (root / rel).read_text(encoding="utf-8")
        tokens += _tokens(content)
        calls += 1
        consulted.append(rel)
        if rel == task["path"] and target_rank is None:
            target_rank = len(consulted)
        if task["answer"] in content:
            found = True
    if not found:
        shown2, grep_text2 = _grep(root, files, [task["unique"]])
        tokens += _tokens(grep_text2)
        calls += 1
        for _score, rel, _lineno, _line in shown2[:1]:
            if rel in consulted:
                continue
            content = (root / rel).read_text(encoding="utf-8")
            tokens += _tokens(content)
            calls += 1
            consulted.append(rel)
            if rel == task["path"] and target_rank is None:
                target_rank = len(consulted)
            if task["answer"] in content:
                found = True
    if measure_memory:
        _cur, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    else:
        peak = 0
    elapsed = time.perf_counter() - start
    return {
        "success": found,
        "tokens": tokens,
        "tool_calls": calls,
        "files_consulted": len(consulted),
        "precision": (1.0 / len(consulted)) if found and consulted else 0.0,
        "recall": 1.0 if found else 0.0,
        "top1": bool(consulted and consulted[0] == task["path"]),
        "mrr": (1.0 / target_rank) if target_rank else 0.0,
        "seconds": elapsed,
        "cpu_seconds": time.process_time() - cpu,
        "peak_memory_bytes": peak,
        "consulted": consulted,
    }


def strategy_b(root: Path, files: list[tuple[str, str, str]], task: dict,
               infer_deps=None, measure_memory: bool = False):
    """Current CloneParity: grep + read + direct deps of consulted files."""
    result = strategy_a(root, files, task, infer_deps, measure_memory)
    if infer_deps:
        for source in list(result["consulted"]):
            for dep in infer_deps.get(source, [])[:2]:
                if dep in result["consulted"] or dep.endswith("__init__.py"):
                    continue
                dep_path = root / dep
                if not dep_path.is_file():
                    continue
                content = dep_path.read_text(encoding="utf-8")
                result["tokens"] += _tokens(content)
                result["tool_calls"] += 1
                result["files_consulted"] += 1
                result["consulted"].append(dep)
                if task["answer"] in content:
                    result["success"] = True
    if result["success"] and result["consulted"]:
        result["precision"] = 1.0 / len(result["consulted"])
    return result


def strategy_c(retriever, task: dict, fusion: str = "weighted",
               budget: int = 1500, measure_memory: bool = False):
    """New engine: progressive search(signature) -> symbol(code)."""
    start = time.perf_counter()
    cpu = time.process_time()
    if measure_memory:
        tracemalloc.start()
    search = retriever.search(
        task["query"], limit=5, budget=min(700, budget), detail="signature",
        fusion=fusion)
    tokens = search["data"]["metrics"]["tokens_used"]
    calls = 1
    consulted = [r["path"] for r in search["data"]["results"]]
    paths = consulted
    target_rank = None
    if task["path"] in paths:
        target_rank = paths.index(task["path"]) + 1
    text = search["text"]
    found = task["answer"] in text
    symbol_name = None
    if search["data"]["results"]:
        top = search["data"]["results"][0]
        matched = top.get("matched_symbols") or []
        if matched:
            symbol_name = matched[0]["qualname"]
    if symbol_name:
        sym = retriever.symbol(symbol_name, budget=budget, detail="code",
                               include_dependencies=False, dedupe=False)
        tokens += sym["data"]["metrics"]["tokens_used"]
        calls += 1
        text += "\n" + sym["text"]
        for match in sym["data"].get("matches", []):
            if match["path"] not in consulted:
                consulted.append(match["path"])
    else:
        # No symbol was proposed by the search results: ask for code detail
        # on the ranked query instead of using any ground-truth symbol.
        fallback = retriever.search(task["query"], limit=1, budget=budget,
                                    detail="code", fusion=fusion)
        tokens += fallback["data"]["metrics"]["tokens_used"]
        calls += 1
        text += "\n" + fallback["text"]
        for hit in fallback["data"]["results"]:
            if hit["path"] not in consulted:
                consulted.append(hit["path"])
    if task["answer"] in text:
        found = True
    if measure_memory:
        _cur, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    else:
        peak = 0
    elapsed = time.perf_counter() - start
    return {
        "success": found,
        "tokens": tokens,
        "tool_calls": calls,
        "files_consulted": len(consulted),
        "precision": (1.0 / len(consulted)) if found and consulted else 0.0,
        "recall": 1.0 if found else 0.0,
        "top1": bool(paths and paths[0] == task["path"]),
        "mrr": (1.0 / target_rank) if target_rank else 0.0,
        "seconds": elapsed,
        "cpu_seconds": time.process_time() - cpu,
        "peak_memory_bytes": peak,
        "consulted": consulted,
    }


def ranking_ablation(retriever, tasks: list[dict]) -> dict:
    """Top-1 / MRR for BM25 alone, BM25+symbols, weighted hybrid and RRF."""
    from cloneparity.codesearch import _parse_query
    variants = {"bm25_only": [], "bm25_symbol_path": [], "weighted": [], "rrf": []}
    for task in tasks:
        terms, _filters = _parse_query(task["query"])
        bm25 = retriever._normalize(retriever._bm25_scores(terms))
        sym, _matched = retriever._symbol_scores(terms, " ".join(terms), None)
        sym_n = retriever._normalize(sym)
        path_n = retriever._normalize(retriever._path_scores(terms, None))
        base = {p: 0.58 * bm25.get(p, 0.0) + 0.27 * sym_n.get(p, 0.0) + 0.15 * path_n.get(p, 0.0)
                for p in set(bm25) | set(sym_n) | set(path_n)}
        graph_n = retriever._normalize(retriever._graph_scores(base))
        rankings = {
            "bm25_only": sorted(bm25.items(), key=lambda kv: (-kv[1], kv[0])),
            "bm25_symbol_path": sorted(
                ((p, 0.58 * bm25.get(p, 0.0) + 0.27 * sym_n.get(p, 0.0) + 0.15 * path_n.get(p, 0.0))
                 for p in set(bm25) | set(sym_n) | set(path_n)),
                key=lambda kv: (-kv[1], kv[0])),
        }
        for fusion in ("weighted", "rrf"):
            ranked = retriever.rank(task["query"], limit=10, fusion=fusion)["hits"]
            rankings[fusion] = [(hit["path"], hit["score"]) for hit in ranked]
        for name, ranked in rankings.items():
            paths = [p for p, _ in ranked]
            rank = paths.index(task["path"]) + 1 if task["path"] in paths else None
            variants[name].append({
                "top1": bool(paths and paths[0] == task["path"]),
                "mrr": (1.0 / rank) if rank else 0.0,
                "found_at_5": bool(rank and rank <= 5),
            })
    return {
        name: {
            "top1_rate": round(sum(1.0 for r in rows if r["top1"]) / len(rows), 4),
            "mrr": round(sum(r["mrr"] for r in rows) / len(rows), 4),
            "recall_at_5": round(sum(1.0 for r in rows if r["found_at_5"]) / len(rows), 4),
        }
        for name, rows in variants.items()
    }


def _summary(records: list[dict]) -> dict:
    if not records:
        return {}
    n = len(records)
    return {
        "runs": n,
        "success_rate": round(sum(r["success"] for r in records) / n, 4),
        "mean_tokens": round(sum(r["tokens"] for r in records) / n, 1),
        "mean_tool_calls": round(sum(r["tool_calls"] for r in records) / n, 2),
        "mean_files_consulted": round(sum(r["files_consulted"] for r in records) / n, 2),
        "mean_precision": round(sum(r["precision"] for r in records) / n, 4),
        "mean_recall": round(sum(r["recall"] for r in records) / n, 4),
        "top1_rate": round(sum(1.0 for r in records if r.get("top1")) / n, 4),
        "mrr": round(sum(r.get("mrr", 0.0) for r in records) / n, 4),
        "mean_seconds": round(sum(r["seconds"] for r in records) / n, 5),
        "mean_cpu_seconds": round(sum(r["cpu_seconds"] for r in records) / n, 5),
        "max_peak_memory_bytes": max(r["peak_memory_bytes"] for r in records),
    }


def run_benchmark(sizes: list[int], tasks: int, repeats: int,
                  workdir: Path) -> dict:
    report: dict = {
        "schema": 1,
        "token_estimator": "ceil(chars/4)",
        "note": ("Local deterministic retrieval harness; no LLM provider was used. "
                 "A = grep + read top 3; B = A + direct Python dependencies from "
                 "cloneparity infer; C = new engine search(signature)+symbol(code)."),
        "tasks_per_repo": tasks,
        "repeats": repeats,
        "sizes": {},
    }
    for size in sizes:
        repo = workdir / f"repo_{size}"
        if repo.exists():
            shutil.rmtree(repo)
        repo.mkdir(parents=True)
        files, selected = generate_repo(repo, size, tasks)
        _init_git(repo)
        # Current CloneParity graph for Python targets (B).
        t0 = time.perf_counter()
        try:
            inferred = infer(str(repo), "python", include_graph=True)
            infer_deps = inferred.get("dependencies", {})
            infer_seconds = time.perf_counter() - t0
            infer_status = "ok"
        except Exception as exc:  # pragma: no cover - defensive benchmark
            infer_deps = {}
            infer_seconds = time.perf_counter() - t0
            infer_status = f"error: {exc}"
        records = {"A": [], "B": [], "C_weighted": [], "C_rrf": []}
        index_seconds = []
        for rep in range(repeats):
            order = ["A", "B", "C_weighted", "C_rrf"]
            if rep % 2:
                order.reverse()
            clear_caches()
            retriever = None
            build_seconds = None
            for name in order:
                if name.startswith("C"):
                    if retriever is None:
                        t0 = time.perf_counter()
                        clear_caches()
                        _idx, retriever = get_retriever(str(repo), cache=False)
                        build_seconds = time.perf_counter() - t0
                        index_seconds.append(build_seconds)
                    fusion = "weighted" if name == "C_weighted" else "rrf"
                    for task in selected:
                        rec = strategy_c(retriever, task, fusion=fusion)
                        rec["task"] = task["unique"]
                        rec["language"] = task["language"]
                        rec["repetition"] = rep
                        records[name].append(rec)
                else:
                    for task in selected:
                        fn = strategy_a if name == "A" else strategy_b
                        rec = fn(repo, files, task, infer_deps)
                        rec["task"] = task["unique"]
                        rec["language"] = task["language"]
                        rec["repetition"] = rep
                        records[name].append(rec)
        # Memory probe: one task per strategy under tracemalloc (timings above
        # are recorded without tracemalloc overhead).
        memory_probe = {}
        if selected:
            probe = selected[0]
            clear_caches()
            _p_idx, probe_retriever = get_retriever(str(repo), cache=False)
            memory_probe = {
                "A": strategy_a(repo, files, probe, infer_deps, True)["peak_memory_bytes"],
                "B": strategy_b(repo, files, probe, infer_deps, True)["peak_memory_bytes"],
                "C_weighted": strategy_c(probe_retriever, probe, "weighted", measure_memory=True)["peak_memory_bytes"],
                "C_rrf": strategy_c(probe_retriever, probe, "rrf", measure_memory=True)["peak_memory_bytes"],
            }
        # Ranking ablation (single retriever, ranking quality only).
        _idx, ablation_retriever = get_retriever(str(repo), cache=False)
        ablation = ranking_ablation(ablation_retriever, selected)
        # Per-language success for C weighted.
        by_language = {}
        for lang in sorted({t["language"] for t in selected}):
            recs = [r for r in records["C_weighted"] if r["language"] == lang]
            by_language[lang] = _summary(recs)
        report["sizes"][str(size)] = {
            "files_generated": len(files),
            "indexed_files": _idx.summary()["files"],
            "tasks": len(selected),
            "infer_seconds": round(infer_seconds, 4),
            "infer_status": infer_status,
            "index_build_seconds_mean": round(sum(index_seconds) / max(1, len(index_seconds)), 4),
            "strategies": {name: _summary(recs) for name, recs in records.items()},
            "ranking_ablation": ablation,
            "memory_probe_bytes": memory_probe,
            "c_weighted_by_language": by_language,
        }
        shutil.rmtree(repo, ignore_errors=True)
    return report


def markdown(report: dict) -> str:
    lines = [
        "# Code-understanding benchmark",
        "",
        report["note"],
        "",
        f"Tasks per repository: {report['tasks_per_repo']}; repetitions: {report['repeats']}.",
        "Tokens use `ceil(chars/4)`.",
        "",
    ]
    for size, data in report["sizes"].items():
        lines += [
            f"## {size} files",
            "",
            f"Infer: {data['infer_seconds']} s ({data['infer_status']}); "
            f"index build: {data['index_build_seconds_mean']} s.",
            "",
            "| Strategy | Success | Mean tokens | Calls | Files | Precision | Seconds | CPU s | Peak RAM |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for name, s in data["strategies"].items():
            lines.append(
                f"| {name} | {s['success_rate']*100:.1f}% | {s['mean_tokens']} | "
                f"{s['mean_tool_calls']} | {s['mean_files_consulted']} | "
                f"{s['mean_precision']*100:.1f}% | {s['mean_seconds']} | "
                f"{s['mean_cpu_seconds']} | {s['max_peak_memory_bytes']} B |")
        lines.append("")
        lines.append("Memory probe (tracemalloc peak, one task): " + ", ".join(
            f"{k}={v} B" for k, v in data.get("memory_probe_bytes", {}).items()))
        lines.append("")
        lines += [
            "Ranking ablation (top-1 / MRR / recall@5):",
            "",
            "| Variant | Top-1 | MRR | Recall@5 |",
            "|---|---:|---:|---:|",
        ]
        for name, m in data["ranking_ablation"].items():
            lines.append(f"| {name} | {m['top1_rate']*100:.1f}% | {m['mrr']:.3f} | {m['recall_at_5']*100:.1f}% |")
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", type=int, nargs="+", default=[500, 1000, 2000])
    ap.add_argument("--tasks", type=int, default=12)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--json")
    ap.add_argument("--markdown")
    ap.add_argument("--workdir", help="temporary parent directory")
    args = ap.parse_args()
    parent = Path(args.workdir) if args.workdir else Path(tempfile.mkdtemp(prefix="cp-bench-"))
    parent.mkdir(parents=True, exist_ok=True)
    try:
        report = run_benchmark(args.sizes, args.tasks, args.repeats, parent)
    finally:
        if not args.workdir:
            shutil.rmtree(parent, ignore_errors=True)
    text = markdown(report)
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2), encoding="utf-8")
    if args.markdown:
        Path(args.markdown).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
