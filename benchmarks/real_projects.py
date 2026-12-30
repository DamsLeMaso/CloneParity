"""Independent real-project benchmark for the code-understanding engine.

Repositories are pinned at release tags/commits (see
``benchmarks/real_projects.json``). Queries were written from public feature
descriptions and README/API semantics, independently of the CloneParity engine;
relevant files were identified from the repositories themselves. Structural
AST tasks use the Python standard-library ``ast`` module as an independent
oracle.

The benchmark compares deterministic local retrieval variants under identical
conditions and interleaved repetitions:

* plain BM25 over file text only
* BM25F field-weighted signal (content + path + symbol fields)
* exact symbol name/qualname lookup
* symbol name/qualname/signature signal
* path-token signal
* BM25F + symbols, BM25F + symbols + paths
* graph-only signal, engine weighted hybrid with graph, engine RRF fusion
* naive grep-style term scan + read top 5 files (tokens read reported)
* engine progressive tools: search(signature), context(auto), search+symbol

No LLM provider is used or claimed. Token counts use the engine's documented
deterministic estimator ``ceil(chars / 4)``.

    python benchmarks/real_projects.py --repos-dir /tmp/opencode/realbench/repos \
        --json /tmp/opencode/realbench/results.json \
        --markdown /tmp/opencode/realbench/results.md
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cloneparity.astquery import ast_search  # noqa: E402
from cloneparity.codeindex import build_index, clear_caches  # noqa: E402
from cloneparity.codesearch import (  # noqa: E402
    _parse_query, estimate_tokens, retriever_for, tokenize_code,
)

DEFAULT_MANIFEST = Path(__file__).with_name("real_projects.json")
VARIANT_ORDER = [
    "bm25_content",
    "bm25f",
    "exact_symbols",
    "symbols",
    "paths",
    "bm25f+symbols",
    "bm25f+symbols+paths",
    "graph_only",
    "weighted",
    "rrf",
    "grep_read_top5",
]


def percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    rank = (len(ordered) - 1) * q
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return float(ordered[lo])
    frac = rank - lo
    return float(ordered[lo] * (1 - frac) + ordered[hi] * frac)


def mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


class ContentBM25:
    """Plain BM25 over file text only (no path/symbol fields), independent of Retriever."""

    def __init__(self, index, k1: float = 1.2, b: float = 0.75):
        self.k1 = k1
        self.b = b
        self.paths = sorted(index.files)
        self.postings: dict[str, dict[str, int]] = {}
        self.doc_len: dict[str, int] = {}
        self.df: dict[str, int] = {}
        for path in self.paths:
            tokens = tokenize_code(index.texts.get(path, ""))
            counts: dict[str, int] = {}
            for token in tokens:
                counts[token] = counts.get(token, 0) + 1
            self.doc_len[path] = len(tokens)
            for term, tf in counts.items():
                self.postings.setdefault(term, {})[path] = tf
                self.df[term] = self.df.get(term, 0) + 1
        self.n_docs = max(1, len(self.paths))
        self.avgdl = (sum(self.doc_len.values()) / self.n_docs) if self.paths else 1.0

    def rank(self, query: str) -> list[str]:
        terms = _parse_query(query)[0]
        scores: dict[str, float] = {}
        for term in dict.fromkeys(terms):
            df = self.df.get(term)
            if not df:
                continue
            idf = math.log(1.0 + (self.n_docs - df + 0.5) / (df + 0.5))
            for path, tf in self.postings.get(term, {}).items():
                dl = self.doc_len[path]
                denom = tf + self.k1 * (1.0 - self.b + self.b * dl / self.avgdl)
                scores[path] = scores.get(path, 0.0) + idf * tf * (self.k1 + 1.0) / denom
        return [p for p, _ in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))]


def combine(*weighted: tuple[float, dict[str, float]]) -> list[str]:
    scores: dict[str, float] = {}
    for weight, values in weighted:
        top = max(values.values()) if values else 0.0
        if top <= 0:
            continue
        for path, value in values.items():
            scores[path] = scores.get(path, 0.0) + weight * (value / top)
    return [p for p, _ in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))]


def exact_symbol_scores(retriever, query: str) -> dict[str, float]:
    lowered = query.strip().lower()
    if not lowered or " " in lowered:
        return {}
    scores: dict[str, float] = {}
    for symbol in retriever.index.symbols:
        if symbol["name"].lower() == lowered or symbol["qualname"].lower() == lowered:
            scores[symbol["path"]] = scores.get(symbol["path"], 0.0) + (
                1.0 if symbol["name"].lower() == lowered else 0.5)
    return scores


def _sorted_scores(scores: dict[str, float]) -> list[str]:
    return [p for p, _ in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))]


def variant_rank(variant: str, retriever, content_bm25: ContentBM25, query: str) -> list[str]:
    """Rank all files with one variant; each call is timed independently."""
    if variant == "grep_read_top5":
        raise ValueError("naive baseline is timed separately")
    if variant == "weighted":
        return [hit["path"] for hit in retriever.rank(
            query, limit=len(retriever.paths), fusion="weighted")["hits"]]
    if variant == "rrf":
        return [hit["path"] for hit in retriever.rank(
            query, limit=len(retriever.paths), fusion="rrf")["hits"]]
    if variant == "bm25_content":
        return content_bm25.rank(query)
    terms, raw_words, _ = _parse_query(query)
    if variant == "exact_symbols":
        return _sorted_scores(exact_symbol_scores(retriever, query))
    if variant == "bm25f":
        return _sorted_scores(retriever._bm25_scores(terms))
    if variant == "symbols":
        return _sorted_scores(retriever._symbol_scores(terms, " ".join(raw_words))[0])
    if variant == "paths":
        return _sorted_scores(retriever._path_scores(terms))
    if variant == "bm25f+symbols":
        return combine((0.65, retriever._bm25_scores(terms)),
                       (0.35, retriever._symbol_scores(terms, " ".join(raw_words))[0]))
    if variant == "bm25f+symbols+paths":
        return combine((0.58, retriever._bm25_scores(terms)),
                       (0.27, retriever._symbol_scores(terms, " ".join(raw_words))[0]),
                       (0.15, retriever._path_scores(terms)))
    if variant == "graph_only":
        bm25_n = retriever._normalize(retriever._bm25_scores(terms))
        sym_n = retriever._normalize(retriever._symbol_scores(terms, " ".join(raw_words))[0])
        path_n = retriever._normalize(retriever._path_scores(terms))
        base: dict[str, float] = {}
        for path in set(bm25_n) | set(sym_n) | set(path_n):
            base[path] = (0.58 * bm25_n.get(path, 0.0) + 0.27 * sym_n.get(path, 0.0)
                          + 0.15 * path_n.get(path, 0.0))
        return _sorted_scores(retriever._normalize(retriever._graph_scores(base)))
    raise ValueError(f"unknown variant {variant}")


def naive_grep_rank(index, lower_texts: dict[str, str], query: str) -> tuple[list[str], int]:
    """Grep-style: score files by raw term occurrence count, then read top 5."""
    words = [w.lower() for w in query.split() if len(w) >= 2]
    scores: dict[str, float] = {}
    for path in sorted(index.files):
        text = lower_texts[path]
        score = 0.0
        for word in words:
            count = text.count(word)
            if count:
                score += min(count, 20)
        if score:
            scores[path] = score
    ranked = [p for p, _ in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))]
    top5 = ranked[:5]
    tokens = sum(estimate_tokens(index.texts.get(p, "")) for p in top5)
    return ranked, tokens


def task_metrics(ranked: list[str], relevant: dict[str, int]) -> dict:
    rel_set = set(relevant)
    top5 = ranked[:5]
    top10 = ranked[:10]

    def recall(k: int) -> float:
        if not rel_set:
            return 0.0
        return len(rel_set.intersection(ranked[:k])) / len(rel_set)

    mrr = 0.0
    for i, path in enumerate(ranked, 1):
        if path in rel_set:
            mrr = 1.0 / i
            break
    dcg = 0.0
    for i, path in enumerate(top10, 1):
        grade = relevant.get(path, 0)
        if grade:
            dcg += (2 ** grade - 1) / math.log2(i + 1)
    ideal_grades = sorted(relevant.values(), reverse=True)[:10]
    idcg = sum((2 ** grade - 1) / math.log2(i + 1) for i, grade in enumerate(ideal_grades, 1))
    ndcg = dcg / idcg if idcg else 0.0
    precision5 = len(rel_set.intersection(top5)) / 5.0
    primary = [p for p, g in relevant.items() if g == max(relevant.values())]
    return {
        "recall@5": recall(5), "recall@10": recall(10), "mrr": mrr,
        "ndcg@10": ndcg, "precision@5": precision5,
        "primary@5": 1.0 if any(p in top5 for p in primary) else 0.0,
    }


def ensure_repo(repo: dict, repos_dir: Path) -> Path:
    target = repos_dir / repo["name"]
    expected = repo["commit"]
    if not target.exists():
        repos_dir.mkdir(parents=True, exist_ok=True)
        cmd = ["git", "clone", "-q", "--depth", "1", "--branch", repo["tag"],
               repo["url"], str(target)]
        subprocess.check_call(cmd)
    head = subprocess.check_output(["git", "-C", str(target), "rev-parse", "HEAD"], text=True).strip()
    if head != expected:
        raise SystemExit(f"{repo['name']}: expected commit {expected}, found {head}")
    return target


def summarize(rows: list[dict]) -> dict:
    out = {}
    for key in ("recall@5", "recall@10", "mrr", "ndcg@10", "precision@5", "primary@5"):
        out[key] = round(mean([row[key] for row in rows]), 4) if rows else 0.0
    latencies = [row["latency_ms"] for row in rows if "latency_ms" in row]
    out["p50_ms"] = round(percentile(latencies, 0.50), 3) if latencies else 0.0
    out["p95_ms"] = round(percentile(latencies, 0.95), 3) if latencies else 0.0
    out["n"] = len(rows)
    if any("tokens" in row for row in rows):
        out["mean_tokens"] = round(mean([row["tokens"] for row in rows]), 1)
    return out


def run_structural(repo: dict, index, repeats: int) -> list[dict]:
    rows = []
    for task in repo.get("structural", []):
        expected = set(task["files"])
        timings = []
        result = None
        for _ in range(repeats):
            start = time.perf_counter()
            result = ast_search(index, task["pattern"], "python", limit=200)
            timings.append((time.perf_counter() - start) * 1000.0)
        matches = result["matches"]
        order = []
        for match in matches:
            if match["path"] not in order:
                order.append(match["path"])
        returned = set(order)
        top5 = order[:5]
        top10 = order[:10]
        rows.append({
            "id": task["id"], "pattern": task["pattern"],
            "expected_files": sorted(expected), "returned_files": sorted(returned),
            "matches": result["count"],
            "recall@5": len(expected.intersection(top5)) / len(expected) if expected else 0.0,
            "recall@10": len(expected.intersection(top10)) / len(expected) if expected else 0.0,
            "precision@5": len(expected.intersection(top5)) / 5.0,
            "exact_set": returned == expected,
            "latency_ms": percentile(timings, 0.50),
        })
    return rows


def run_repo(repo: dict, repos_dir: Path, repeats: int, log=print) -> dict:
    path = ensure_repo(repo, repos_dir)
    clear_caches()
    t0 = time.perf_counter()
    index = build_index(path, cache=False)
    cold_ms = (time.perf_counter() - t0) * 1000.0

    # Memory is measured in a separate build so tracemalloc's allocation
    # tracing overhead does not distort the cold-index latency above.
    clear_caches()
    tracemalloc.start()
    memory_index = build_index(path, cache=False)
    _, build_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    del memory_index

    t0 = time.perf_counter()
    retriever = retriever_for(index)
    retriever_ms = (time.perf_counter() - t0) * 1000.0
    index._retriever = None
    tracemalloc.start()
    memory_retriever = retriever_for(index)
    _, retriever_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    del memory_retriever
    index._retriever = retriever

    content_bm25 = ContentBM25(index)
    lower_texts = {p: index.texts.get(p, "").lower() for p in index.files}
    code_files = [p for p, rec in index.files.items()
                  if rec["language"] not in ("markdown", "text", "unknown")]

    task_rows: list[dict] = []
    engine_rows: list[dict] = []
    for task in repo["tasks"]:
        query = task["query"]
        relevant = task["relevant"]
        variant_rows: dict[str, list[dict]] = {v: [] for v in VARIANT_ORDER}
        variant_lat: dict[str, list[float]] = {v: [] for v in VARIANT_ORDER}
        last_rankings: dict[str, list[str]] = {}
        naive_tokens = 0
        for _ in range(repeats):
            for variant in VARIANT_ORDER[:-1]:
                v_start = time.perf_counter()
                ranked = variant_rank(variant, retriever, content_bm25, query)
                variant_lat[variant].append((time.perf_counter() - v_start) * 1000.0)
                last_rankings[variant] = ranked
            n_start = time.perf_counter()
            naive_ranked, naive_tokens = naive_grep_rank(index, lower_texts, query)
            variant_lat["grep_read_top5"].append((time.perf_counter() - n_start) * 1000.0)
            last_rankings["grep_read_top5"] = naive_ranked
        for variant in VARIANT_ORDER:
            metrics = task_metrics(last_rankings[variant], relevant)
            metrics["latency_ms"] = percentile(variant_lat[variant], 0.50)
            if variant == "grep_read_top5":
                metrics["tokens"] = naive_tokens
            variant_rows[variant].append(metrics)
        for variant in VARIANT_ORDER:
            for metrics in variant_rows[variant]:
                task_rows.append({
                    "repo": repo["name"], "language": repo["language"], "task": task["id"],
                    "kind": task["kind"], "variant": variant, **metrics,
                })

        # Engine tool workflows (measured once per task for tokens; latency median of repeats).
        search_times = []
        search_result = None
        for _ in range(repeats):
            start = time.perf_counter()
            search_result = retriever.search(query, detail="signature", limit=5, budget=800)
            search_times.append((time.perf_counter() - start) * 1000.0)
        search_paths = [r["path"] for r in search_result["data"]["results"]]
        primary = [p for p, g in relevant.items() if g == max(relevant.values())]
        matched = search_result["data"]["results"]
        symbol_name = ""
        if matched and matched[0].get("matched_symbols"):
            symbol_name = matched[0]["matched_symbols"][0]["name"]
        symbol_times = []
        symbol_result = None
        if symbol_name:
            for _ in range(repeats):
                start = time.perf_counter()
                symbol_result = retriever.symbol(symbol_name, detail="code", budget=1200, limit=1)
                symbol_times.append((time.perf_counter() - start) * 1000.0)
            symbol_paths = [m["path"] for m in symbol_result["data"]["matches"]]
            symbol_tokens = symbol_result["data"]["metrics"]["tokens_used"]
            symbol_p50 = percentile(symbol_times, 0.50)
        else:
            symbol_paths = []
            symbol_tokens = 0
            symbol_p50 = 0.0
        combined_paths = search_paths + [p for p in symbol_paths if p not in search_paths]
        context_times = []
        context_result = None
        for _ in range(repeats):
            start = time.perf_counter()
            context_result = retriever.context(query, detail="auto", budget=1200, limit=5)
            context_times.append((time.perf_counter() - start) * 1000.0)
        context_paths = [f["path"] for f in context_result["data"]["files"]]

        # Direct symbol lookup is only applicable to identifier queries.
        direct_symbol = None
        if task["kind"] == "symbol":
            direct_times = []
            direct_result = None
            for _ in range(repeats):
                start = time.perf_counter()
                direct_result = retriever.symbol(query.strip(), detail="code", budget=1200, limit=3)
                direct_times.append((time.perf_counter() - start) * 1000.0)
            direct_paths = [m["path"] for m in direct_result["data"]["matches"]]
            direct_symbol = {
                "primary@5": 1.0 if any(p in direct_paths for p in primary) else 0.0,
                "recall@5": len(set(relevant).intersection(direct_paths)) / len(relevant),
                "tokens": direct_result["data"]["metrics"]["tokens_used"],
                "p50_ms": percentile(direct_times, 0.50),
            }

        engine_rows.append({
            "repo": repo["name"], "language": repo["language"], "task": task["id"],
            "kind": task["kind"],
            "search_primary@5": 1.0 if any(p in search_paths for p in primary) else 0.0,
            "search_recall@5": len(set(relevant).intersection(search_paths)) / len(relevant),
            "search_tokens": search_result["data"]["metrics"]["tokens_used"],
            "search_p50_ms": percentile(search_times, 0.50),
            "context_primary@5": 1.0 if any(p in context_paths for p in primary) else 0.0,
            "context_recall@5": len(set(relevant).intersection(context_paths)) / len(relevant),
            "context_tokens": context_result["data"]["metrics"]["tokens_used"],
            "context_p50_ms": percentile(context_times, 0.50),
            "two_call_primary": 1.0 if any(p in combined_paths for p in primary) else 0.0,
            "two_call_recall": len(set(relevant).intersection(combined_paths)) / len(relevant),
            "two_call_tokens": search_result["data"]["metrics"]["tokens_used"] + symbol_tokens,
            "two_call_p50_ms": percentile(search_times, 0.50) + symbol_p50,
            "symbol_name": symbol_name,
            "direct_symbol": direct_symbol,
        })

    structural_rows = run_structural(repo, index, repeats)
    meta = {
        "name": repo["name"], "tag": repo["tag"], "commit": repo["commit"],
        "language": repo["language"], "files": len(index.files), "code_files": len(code_files),
        "symbols": len(index.symbols), "edges": sum(len(v) for v in index.edges.values()),
        "cold_index_ms": round(cold_ms, 1), "retriever_ms": round(retriever_ms, 1),
        "build_peak_mb": round(build_peak / (1024 * 1024), 2),
        "retriever_peak_mb": round(retriever_peak / (1024 * 1024), 2),
        "structural": structural_rows,
    }
    log(f"[{repo['name']}] files={meta['files']} symbols={meta['symbols']} "
        f"cold={meta['cold_index_ms']}ms retriever={meta['retriever_ms']}ms "
        f"build_peak={meta['build_peak_mb']}MB retriever_peak={meta['retriever_peak_mb']}MB")
    return {"meta": meta, "tasks": task_rows, "engine": engine_rows}


def aggregate(task_rows: list[dict], engine_rows: list[dict], metas: list[dict]) -> dict:
    by_variant = {}
    for variant in VARIANT_ORDER:
        rows = [r for r in task_rows if r["variant"] == variant]
        by_variant[variant] = summarize(rows)
    by_repo = {}
    for meta in metas:
        repo = meta["name"]
        by_repo[repo] = {}
        for variant in VARIANT_ORDER:
            rows = [r for r in task_rows if r["variant"] == variant and r["repo"] == repo]
            by_repo[repo][variant] = summarize(rows)
    by_language = {}
    for meta in metas:
        lang = meta["language"]
        if lang not in by_language:
            by_language[lang] = {v: [] for v in VARIANT_ORDER}
        for variant in VARIANT_ORDER:
            by_language[lang][variant].extend(
                r for r in task_rows if r["variant"] == variant and r["repo"] == meta["name"])
    by_language = {lang: {v: summarize(rows) for v, rows in variants.items()}
                   for lang, variants in by_language.items()}
    by_kind = {}
    for kind in ("concept", "symbol"):
        by_kind[kind] = {}
        for variant in VARIANT_ORDER:
            rows = [r for r in task_rows if r["variant"] == variant and r["kind"] == kind]
            by_kind[kind][variant] = summarize(rows)
    size_buckets = {"small(<150)": [], "medium(150-300)": [], "large(>300)": []}
    for meta in metas:
        count = meta["code_files"]
        bucket = "small(<150)" if count < 150 else ("medium(150-300)" if count <= 300 else "large(>300)")
        size_buckets[bucket].append(meta["name"])
    by_size = {}
    for bucket, names in size_buckets.items():
        by_size[bucket] = {}
        for variant in VARIANT_ORDER:
            rows = [r for r in task_rows if r["variant"] == variant and r["repo"] in names]
            by_size[bucket][variant] = summarize(rows)
    direct_rows = [r["direct_symbol"] for r in engine_rows if r.get("direct_symbol")]
    engine_summary = {
        "tasks": len(engine_rows),
        "search_primary@5": round(mean([r["search_primary@5"] for r in engine_rows]), 4),
        "search_recall@5": round(mean([r["search_recall@5"] for r in engine_rows]), 4),
        "search_tokens": round(mean([r["search_tokens"] for r in engine_rows]), 1),
        "search_p50_ms": round(percentile([r["search_p50_ms"] for r in engine_rows], 0.50), 3),
        "search_p95_ms": round(percentile([r["search_p50_ms"] for r in engine_rows], 0.95), 3),
        "context_primary@5": round(mean([r["context_primary@5"] for r in engine_rows]), 4),
        "context_recall@5": round(mean([r["context_recall@5"] for r in engine_rows]), 4),
        "context_tokens": round(mean([r["context_tokens"] for r in engine_rows]), 1),
        "context_p50_ms": round(percentile([r["context_p50_ms"] for r in engine_rows], 0.50), 3),
        "two_call_primary": round(mean([r["two_call_primary"] for r in engine_rows]), 4),
        "two_call_recall": round(mean([r["two_call_recall"] for r in engine_rows]), 4),
        "two_call_tokens": round(mean([r["two_call_tokens"] for r in engine_rows]), 1),
        "two_call_p50_ms": round(percentile([r["two_call_p50_ms"] for r in engine_rows], 0.50), 3),
        "symbol_tasks": len(direct_rows),
        "direct_symbol_primary@5": round(mean([r["primary@5"] for r in direct_rows]), 4) if direct_rows else 0.0,
        "direct_symbol_recall@5": round(mean([r["recall@5"] for r in direct_rows]), 4) if direct_rows else 0.0,
        "direct_symbol_tokens": round(mean([r["tokens"] for r in direct_rows]), 1) if direct_rows else 0.0,
        "direct_symbol_p50_ms": round(percentile([r["p50_ms"] for r in direct_rows], 0.50), 3) if direct_rows else 0.0,
    }
    structural = [row for meta in metas for row in meta["structural"]]
    structural_summary = {
        "tasks": len(structural),
        "recall@5": round(mean([r["recall@5"] for r in structural]), 4) if structural else 0.0,
        "recall@10": round(mean([r["recall@10"] for r in structural]), 4) if structural else 0.0,
        "precision@5": round(mean([r["precision@5"] for r in structural]), 4) if structural else 0.0,
        "exact_set": round(mean([1.0 if r["exact_set"] else 0.0 for r in structural]), 4) if structural else 0.0,
        "p50_ms": round(percentile([r["latency_ms"] for r in structural], 0.50), 3) if structural else 0.0,
        "p95_ms": round(percentile([r["latency_ms"] for r in structural], 0.95), 3) if structural else 0.0,
    }
    return {
        "by_variant": by_variant, "by_repo": by_repo, "by_language": by_language,
        "by_kind": by_kind, "by_size": by_size, "engine": engine_summary,
        "structural": structural_summary, "structural_rows": structural,
    }


def write_markdown(result: dict, path: Path) -> None:
    lines: list[str] = []
    lines.append("# Real-project code-understanding benchmark\n")
    lines.append(f"Repositories: {len(result['repos'])}; tasks: {result['summary']['by_variant']['weighted']['n']} "
                 f"(concept + symbol); repeats: {result['repeats']}.\n")
    lines.append("## Repositories\n")
    lines.append("| Repo | Language | Tag | Files | Code files | Symbols | Edges | Cold index ms | Retriever ms | Build peak MB | Retriever peak MB |")
    lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for meta in result["repos"]:
        lines.append(f"| {meta['name']} | {meta['language']} | {meta['tag']} | {meta['files']} | "
                     f"{meta['code_files']} | {meta['symbols']} | {meta['edges']} | {meta['cold_index_ms']} | "
                     f"{meta['retriever_ms']} | {meta['build_peak_mb']} | {meta['retriever_peak_mb']} |")
    lines.append("\n## Overall ranking\n")
    lines.append("| Variant | Recall@5 | Recall@10 | MRR | NDCG@10 | P@5 | Primary@5 | P50 ms | P95 ms | Mean tokens |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for variant in VARIANT_ORDER:
        row = result["summary"]["by_variant"][variant]
        tokens = f"{row['mean_tokens']:.0f}" if "mean_tokens" in row else "—"
        lines.append(f"| {variant} | {row['recall@5']:.3f} | {row['recall@10']:.3f} | {row['mrr']:.3f} | "
                     f"{row['ndcg@10']:.3f} | {row['precision@5']:.3f} | {row['primary@5']:.3f} | "
                     f"{row['p50_ms']:.2f} | {row['p95_ms']:.2f} | {tokens} |")
    lines.append("\n## Engine tools\n")
    eng = result["summary"]["engine"]
    lines.append("| Workflow | Primary@5 | Recall@5 | Mean tokens | P50 ms |")
    lines.append("|---|---:|---:|---:|---:|")
    lines.append(f"| search(signature, budget 800) | {eng['search_primary@5']:.3f} | {eng['search_recall@5']:.3f} | {eng['search_tokens']:.0f} | {eng['search_p50_ms']:.2f} |")
    lines.append(f"| context(auto, budget 1200) | {eng['context_primary@5']:.3f} | {eng['context_recall@5']:.3f} | {eng['context_tokens']:.0f} | {eng['context_p50_ms']:.2f} |")
    lines.append(f"| search + symbol(code, budget 1200) | {eng['two_call_primary']:.3f} | {eng['two_call_recall']:.3f} | {eng['two_call_tokens']:.0f} | {eng['two_call_p50_ms']:.2f} |")
    lines.append(f"| symbol direct (symbol tasks, n={eng['symbol_tasks']}) | {eng['direct_symbol_primary@5']:.3f} | {eng['direct_symbol_recall@5']:.3f} | {eng['direct_symbol_tokens']:.0f} | {eng['direct_symbol_p50_ms']:.2f} |")
    lines.append("\n## Structural AST (Python only)\n")
    st = result["summary"]["structural"]
    lines.append(f"{st['tasks']} patterns; file recall@5={st['recall@5']:.3f}, recall@10={st['recall@10']:.3f}, "
                 f"precision@5={st['precision@5']:.3f}, exact file-set={st['exact_set']:.3f}, "
                 f"P50={st['p50_ms']:.2f} ms, P95={st['p95_ms']:.2f} ms.\n")
    lines.append("| Task | Pattern | Matches | Expected files | Returned files | Exact set | P50 ms |")
    lines.append("|---|---|---:|---:|---:|---|---:|")
    for row in result["summary"]["structural_rows"]:
        lines.append(f"| {row['id']} | `{row['pattern']}` | {row['matches']} | {len(row['expected_files'])} | "
                     f"{len(row['returned_files'])} | {'yes' if row['exact_set'] else 'no'} | {row['latency_ms']:.2f} |")
    lines.append("\n## By repository (weighted, RRF, BM25F, exact symbols)\n")
    lines.append("| Repo | Variant | Recall@5 | Recall@10 | MRR | NDCG@10 | P@5 | P50 ms |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|")
    for meta in result["repos"]:
        for variant in ("bm25_content", "bm25f", "exact_symbols", "symbols", "bm25f+symbols+paths", "weighted", "rrf", "grep_read_top5"):
            row = result["summary"]["by_repo"][meta["name"]][variant]
            lines.append(f"| {meta['name']} | {variant} | {row['recall@5']:.3f} | {row['recall@10']:.3f} | "
                         f"{row['mrr']:.3f} | {row['ndcg@10']:.3f} | {row['precision@5']:.3f} | {row['p50_ms']:.2f} |")
    lines.append("\n## By language (weighted vs BM25F vs exact symbols)\n")
    lines.append("| Language | Variant | Recall@5 | Recall@10 | MRR | NDCG@10 | P@5 |")
    lines.append("|---|---|---:|---:|---:|---:|---:|")
    for lang in sorted(result["summary"]["by_language"]):
        for variant in ("bm25_content", "bm25f", "exact_symbols", "weighted", "rrf"):
            row = result["summary"]["by_language"][lang][variant]
            lines.append(f"| {lang} | {variant} | {row['recall@5']:.3f} | {row['recall@10']:.3f} | "
                         f"{row['mrr']:.3f} | {row['ndcg@10']:.3f} | {row['precision@5']:.3f} |")
    lines.append("\n## By query kind\n")
    lines.append("| Kind | Variant | Recall@5 | MRR | NDCG@10 | Primary@5 |")
    lines.append("|---|---|---:|---:|---:|---:|")
    for kind in ("concept", "symbol"):
        for variant in ("bm25_content", "bm25f", "exact_symbols", "symbols", "weighted", "rrf"):
            row = result["summary"]["by_kind"][kind][variant]
            lines.append(f"| {kind} | {variant} | {row['recall@5']:.3f} | {row['mrr']:.3f} | "
                         f"{row['ndcg@10']:.3f} | {row['primary@5']:.3f} |")
    lines.append("\n## By repository size\n")
    lines.append("| Size bucket | Variant | Recall@5 | MRR | NDCG@10 | P50 ms |")
    lines.append("|---|---|---:|---:|---:|---:|")
    for bucket in ("small(<150)", "medium(150-300)", "large(>300)"):
        for variant in ("bm25_content", "bm25f", "exact_symbols", "weighted", "rrf"):
            row = result["summary"]["by_size"][bucket][variant]
            if row["n"] == 0:
                continue
            lines.append(f"| {bucket} | {variant} | {row['recall@5']:.3f} | {row['mrr']:.3f} | "
                         f"{row['ndcg@10']:.3f} | {row['p50_ms']:.2f} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--repos-dir", type=Path, default=Path("/tmp/opencode/realbench/repos"))
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--json", type=Path, default=None)
    parser.add_argument("--markdown", type=Path, default=None)
    parser.add_argument("--only", nargs="*", default=None)
    args = parser.parse_args()

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    repos = manifest["repos"]
    if args.only:
        repos = [r for r in repos if r["name"] in set(args.only)]
    results = {"repeats": args.repeats, "manifest": str(args.manifest), "repos": [], "tasks": [], "engine": []}
    for repo in repos:
        result = run_repo(repo, args.repos_dir, args.repeats)
        results["repos"].append(result["meta"])
        results["tasks"].extend(result["tasks"])
        results["engine"].extend(result["engine"])
    results["summary"] = aggregate(results["tasks"], results["engine"], results["repos"])
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(results, indent=2), encoding="utf-8")
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        write_markdown(results, args.markdown)
    summary = results["summary"]
    print("\nOverall ranking:")
    for variant in VARIANT_ORDER:
        row = summary["by_variant"][variant]
        tokens = f" tokens={row['mean_tokens']:.0f}" if "mean_tokens" in row else ""
        print(f"  {variant:22s} R@5={row['recall@5']:.3f} R@10={row['recall@10']:.3f} "
              f"MRR={row['mrr']:.3f} NDCG@10={row['ndcg@10']:.3f} P@5={row['precision@5']:.3f} "
              f"P50={row['p50_ms']:.2f}ms P95={row['p95_ms']:.2f}ms{tokens}")
    eng = summary["engine"]
    print(f"\nEngine: search primary@5={eng['search_primary@5']:.3f} tokens={eng['search_tokens']:.0f} "
          f"p50={eng['search_p50_ms']:.2f}ms; context primary@5={eng['context_primary@5']:.3f} "
          f"tokens={eng['context_tokens']:.0f}; two-call primary={eng['two_call_primary']:.3f} "
          f"tokens={eng['two_call_tokens']:.0f}; direct symbol primary@5={eng['direct_symbol_primary@5']:.3f} "
          f"(n={eng['symbol_tasks']}) tokens={eng['direct_symbol_tokens']:.0f}")
    st = summary["structural"]
    print(f"AST structural: tasks={st['tasks']} R@5={st['recall@5']:.3f} exact_set={st['exact_set']:.3f} "
          f"p50={st['p50_ms']:.2f}ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
