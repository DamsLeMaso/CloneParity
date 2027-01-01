"""Scale benchmark for the code-understanding engine (5k / 10k / 50k files).

Measures cold index build, cached hit, incremental rebuild after a one-file
edit, repeated search latency/tokens, concurrent search and process peak RSS.
Each repository size runs in its own worker subprocess so peak memory is
isolated. No LLM provider is used or claimed; token counts use the engine's
deterministic ``ceil(chars/4)`` estimator.

    python benchmarks/scale.py --sizes 5000 10000 50000 \
        --workdir /tmp/opencode/scale --json /tmp/opencode/scale/results.json \
        --markdown /tmp/opencode/scale/results.md
"""
from __future__ import annotations

import argparse
import concurrent.futures
import gc
import json
import os
import random
import resource
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _rss_mb() -> float:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024.0, 1)
    except OSError:
        pass
    return 0.0


def _peak_mb() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)


def _python_file(i: int, folder: str, prev: str | None) -> tuple[str, str]:
    rel = f"{folder}/mod_{i:05d}.py"
    lines = ['"""Synthetic scale-benchmark module."""']
    if prev:
        lines.append(f"from .{prev} import process_{i - 1:05d}")
    lines += [
        f"UNIQUE_{i:05d} = 'scale-marker-{i:05d}'",
        "",
        f"class Service{i:05d}:",
        f"    def __init__(self, value):",
        "        self.value = value",
        "",
        f"    def handle_{i:05d}(self, request):",
        "        payload = request.get('value', 0)",
        f"        return self._normalize(payload) + {i % 97}",
        "",
        "    def _normalize(self, value):",
        "        return value + 1",
        "",
        f"def process_{i:05d}(payload, state=None):",
        f'    """Process request payload {i:05d} and return the result."""',
        "    result = payload.get('value', 0) * 2",
        "    if state is not None:",
        "        state['queue'] = state.get('queue', 0) + result",
        "    return result",
        "",
        f"def helper_{i:05d}(request):",
        "    return process_" + f"{i:05d}" + "(request)",
        "",
    ]
    if prev:
        lines.append(f"# references process_{i - 1:05d}")
    return rel, "\n".join(lines)


def _ts_file(i: int, folder: str, prev: str | None) -> tuple[str, str]:
    rel = f"{folder}/mod_{i:05d}.ts"
    imp = f'import {{ process_{i - 1:05d} }} from "./{prev}";\n' if prev else ""
    content = (
        f'{imp}export interface Payload{i:05d} {{ value: number; }}\n'
        f"export class Service{i:05d} {{\n"
        f"  handle(request: Payload{i:05d}): number {{\n"
        f"    return request.value + {i % 89};\n"
        "  }\n"
        "}\n"
        f"export function process_{i:05d}(request: Payload{i:05d}): number {{\n"
        "  const normalized = request.value * 2;\n"
        f"  return normalized + {i % 53};\n"
        "}\n"
        f'export const marker_{i:05d} = "scale-ts-{i:05d}";\n'
    )
    return rel, content


def _go_file(i: int, folder: str) -> tuple[str, str]:
    rel = f"{folder}/mod_{i:05d}.go"
    content = (
        f"package mod{i:05d}\n\n"
        f"type Service{i:05d} struct {{ Value int }}\n\n"
        f"func (s *Service{i:05d}) Handle(request int) int {{\n"
        f"    return request + {i % 71}\n"
        "}\n\n"
        f"func Process{i:05d}(request int) int {{\n"
        f"    return request * 2 + {i % 41}\n"
        "}\n"
    )
    return rel, content


def _rust_file(i: int, folder: str) -> tuple[str, str]:
    rel = f"{folder}/mod_{i:05d}.rs"
    content = (
        f"pub struct Service{i:05d} {{ pub value: i32 }}\n\n"
        f"impl Service{i:05d} {{\n"
        f"    pub fn handle(&self, request: i32) -> i32 {{\n"
        f"        request + {i % 61}\n"
        "    }\n"
        "}\n\n"
        f"pub fn process_{i:05d}(request: i32) -> i32 {{\n"
        f"    request * 2 + {i % 37}\n"
        "}\n"
    )
    return rel, content


def generate_repo(root: Path, size: int) -> list[str]:
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    per_dir = 100
    targets: list[str] = []
    for i in range(size):
        folder = f"src/d{i // per_dir:04d}"
        prev = f"mod_{i - 1:05d}" if i % per_dir else None
        slot = i % 20
        if slot < 15:
            rel, content = _python_file(i, folder, prev)
        elif slot < 18:
            rel, content = _ts_file(i, folder, prev)
        elif slot == 18:
            rel, content = _go_file(i, folder)
        else:
            rel, content = _rust_file(i, folder)
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        if slot < 15:
            targets.append(rel)
        elif i % 7 == 0:
            targets.append(rel)
    (root / "README.md").write_text(f"# Scale benchmark\n\n{size} files.\n", encoding="utf-8")
    for args in (("init", "-q"), ("config", "user.name", "Benchmark"),
                 ("config", "user.email", "benchmark@example.invalid"),
                 ("config", "commit.gpgsign", "false"), ("add", "-A"),
                 ("commit", "-qm", "scale benchmark repository")):
        subprocess.run(["git", *args], cwd=root, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return targets


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((p / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 3)


def worker(repo: Path, size: int, queries: list[str], repeats: int) -> dict:
    from cloneparity.codeindex import build_index, clear_caches
    from cloneparity.codesearch import retriever_for

    clear_caches()
    rss_start = _rss_mb()
    t0 = time.perf_counter()
    index = build_index(repo, cache=True)
    cold_build = time.perf_counter() - t0
    t1 = time.perf_counter()
    retriever = retriever_for(index)
    cold_retriever = time.perf_counter() - t1
    rss_after_cold = _rss_mb()
    peak_after_cold = _peak_mb()
    stats = index.summary()

    # Cached hit on unchanged working tree.
    t2 = time.perf_counter()
    index_cached = build_index(repo, cache=True)
    cached_build = time.perf_counter() - t2
    t3 = time.perf_counter()
    retriever_cached = retriever_for(index_cached)
    cached_retriever = time.perf_counter() - t3
    assert index_cached is index and retriever_cached is retriever

    # One-file edit invalidates the index snapshot; unchanged files reuse the
    # previous parsed records. Drop the old snapshot first (and collect its
    # index<->retriever cycle) so peak RSS reflects one live snapshot.
    files = sorted(index.files)
    edited = files[len(files) // 2]
    edit_path = repo / edited
    with edit_path.open("a", encoding="utf-8") as handle:
        handle.write("\ndef added_after_edit(value):\n    return value + 1\n")
    del index_cached, retriever_cached, index, retriever
    gc.collect()
    t4 = time.perf_counter()
    inc_index = build_index(repo, cache=True)
    incremental_build = time.perf_counter() - t4
    t5 = time.perf_counter()
    inc_retriever = retriever_for(inc_index)
    incremental_retriever = time.perf_counter() - t5
    incremental_total = incremental_build + incremental_retriever
    rss_after_inc = _rss_mb()
    peak_after_inc = _peak_mb()

    # Repeated searches (warm).
    latencies: list[float] = []
    tokens: list[int] = []
    errors = 0
    for _ in range(repeats):
        for query in queries:
            start = time.perf_counter()
            try:
                result = inc_retriever.search(query, limit=10, detail="summary")
                tokens.append(result["data"]["metrics"]["tokens_used"])
            except Exception:
                errors += 1
            latencies.append((time.perf_counter() - start) * 1000.0)
    search_p50 = _percentile(latencies, 50)
    search_p95 = _percentile(latencies, 95)
    search_p99 = _percentile(latencies, 99)
    rss_after_search = _rss_mb()
    peak_after_search = _peak_mb()

    # Context calls (includes recent Git history and architecture).
    ctx_latencies: list[float] = []
    ctx_tokens: list[int] = []
    for query in queries[: min(10, len(queries))]:
        start = time.perf_counter()
        result = inc_retriever.context(query, budget=1200, detail="snippets", limit=5)
        ctx_tokens.append(result["data"]["metrics"]["tokens_used"])
        ctx_latencies.append((time.perf_counter() - start) * 1000.0)

    # Concurrent reads on the shared retriever.
    def _one(q: str) -> str | None:
        res = inc_retriever.search(q, limit=5, detail="summary")
        items = res["data"]["results"]
        return items[0]["path"] if items else None

    t6 = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        concurrent_results = list(pool.map(_one, queries * 2))
    concurrent_wall_ms = round((time.perf_counter() - t6) * 1000.0, 1)
    concurrent_errors = sum(1 for item in concurrent_results if item is None)
    concurrent_qps = round(len(concurrent_results) / max(0.0001, (time.perf_counter() - t6)), 1)

    return {
        "size": size,
        "indexed_files": stats["files"],
        "symbols": stats["symbols"],
        "edges": stats["edges"],
        "languages": stats["languages"],
        "cold_build_ms": round(cold_build * 1000.0, 1),
        "cold_retriever_ms": round(cold_retriever * 1000.0, 1),
        "cold_total_ms": round((cold_build + cold_retriever) * 1000.0, 1),
        "cached_build_ms": round(cached_build * 1000.0, 3),
        "cached_retriever_ms": round(cached_retriever * 1000.0, 3),
        "incremental_build_ms": round(incremental_build * 1000.0, 1),
        "incremental_retriever_ms": round(incremental_retriever * 1000.0, 1),
        "incremental_total_ms": round(incremental_total * 1000.0, 1),
        "search_calls": len(latencies),
        "search_p50_ms": search_p50,
        "search_p95_ms": search_p95,
        "search_p99_ms": search_p99,
        "search_errors": errors,
        "search_mean_tokens": round(sum(tokens) / len(tokens), 1) if tokens else 0.0,
        "context_calls": len(ctx_latencies),
        "context_p50_ms": _percentile(ctx_latencies, 50),
        "context_p95_ms": _percentile(ctx_latencies, 95),
        "context_mean_tokens": round(sum(ctx_tokens) / len(ctx_tokens), 1) if ctx_tokens else 0.0,
        "concurrent_workers": 8,
        "concurrent_calls": len(concurrent_results),
        "concurrent_wall_ms": concurrent_wall_ms,
        "concurrent_qps": concurrent_qps,
        "concurrent_errors": concurrent_errors,
        "rss_start_mb": rss_start,
        "rss_after_cold_mb": rss_after_cold,
        "rss_after_incremental_mb": rss_after_inc,
        "rss_after_search_mb": rss_after_search,
        "peak_after_cold_mb": peak_after_cold,
        "peak_after_incremental_mb": peak_after_inc,
        "peak_after_search_mb": peak_after_search,
    }


def profile_worker(repo: Path, size: int, queries: list[str]) -> dict:
    import cProfile
    import io
    import pstats
    from cloneparity.codeindex import build_index, clear_caches
    from cloneparity.codesearch import retriever_for

    clear_caches()
    profiler = cProfile.Profile()
    profiler.enable()
    index = build_index(repo, cache=False)
    retriever = retriever_for(index)
    for query in queries[:5]:
        retriever.search(query, limit=10, detail="summary")
    profiler.disable()
    stream = io.StringIO()
    pstats.Stats(profiler, stream=stream).sort_stats("cumulative").print_stats(35)
    return {"size": size, "profile": stream.getvalue()}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sizes", type=int, nargs="+", default=[5000, 10000, 50000])
    parser.add_argument("--workdir", type=Path, default=Path("/tmp/opencode/scale"))
    parser.add_argument("--repeats", type=int, default=4, help="passes over the query list")
    parser.add_argument("--queries", type=int, default=25)
    parser.add_argument("--json", type=Path, default=None)
    parser.add_argument("--markdown", type=Path, default=None)
    parser.add_argument("--keep", action="store_true", help="keep generated repositories")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--repo", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--size", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--queries-json", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--profile", action="store_true", help="also print a cProfile report for the first size")
    args = parser.parse_args()

    if args.worker:
        queries = json.loads(args.queries_json.read_text(encoding="utf-8"))
        print(json.dumps(worker(args.repo, args.size, queries, args.repeats)))
        return 0

    args.workdir.mkdir(parents=True, exist_ok=True)
    report = {"sizes": [], "repeats": args.repeats, "query_count": args.queries}
    for size in args.sizes:
        repo = args.workdir / f"repo-{size}"
        if not (repo / ".git").exists():
            t0 = time.perf_counter()
            targets = generate_repo(repo, size)
            print(f"[generate {size}] {time.perf_counter() - t0:.1f}s", file=sys.stderr)
        else:
            # Rebuild query list deterministically from existing paths.
            targets = [str(p.relative_to(repo)) for p in sorted(repo.glob("src/*/*.py"))]
        rng = random.Random(1000 + size)
        queries: list[str] = []
        for rel in targets:
            stem = Path(rel).stem
            if stem.startswith("mod_"):
                idx = stem.split("_", 1)[1]
                queries.append(f"process_{idx} request payload")
        rng.shuffle(queries)
        queries = queries[: args.queries]
        qfile = args.workdir / f"queries-{size}.json"
        qfile.write_text(json.dumps(queries), encoding="utf-8")
        cmd = [sys.executable, str(Path(__file__).resolve()), "--worker",
               "--repo", str(repo), "--size", str(size),
               "--queries-json", str(qfile), "--repeats", str(args.repeats)]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
        result = json.loads(proc.stdout.strip().splitlines()[-1])
        result["query"] = queries[0] if queries else ""
        report["sizes"].append(result)
        print(f"[{size}] files={result['indexed_files']} symbols={result['symbols']} "
              f"cold={result['cold_total_ms']}ms incr={result['incremental_total_ms']}ms "
              f"searchP50={result['search_p50_ms']}ms peak={result['peak_after_search_mb']}MB",
              file=sys.stderr)
        if args.profile and size == args.sizes[0]:
            prof_cmd = [sys.executable, str(Path(__file__).resolve()), "--worker",
                        "--repo", str(repo), "--size", str(size),
                        "--queries-json", str(qfile), "--profile"]
            # Reuse a small inline profiler instead of a separate mode.
            code = (
                "import sys, json; sys.path.insert(0, %r); "
                "from pathlib import Path; from benchmarks.scale import profile_worker; "
                "print(json.dumps(profile_worker(Path(%r), %d, json.loads(Path(%r).read_text()))))"
                % (str(ROOT), str(repo), size, str(qfile))
            )
            prof = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
            report["profile"] = json.loads(prof.stdout.strip().splitlines()[-1])
            print(report["profile"]["profile"], file=sys.stderr)
        if not args.keep and size != args.sizes[-1]:
            shutil.rmtree(repo, ignore_errors=True)
    if args.json:
        args.json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    if args.markdown:
        lines = [
            "# Scale benchmark", "",
            f"Sizes: {', '.join(str(s) for s in args.sizes)} files; "
            f"{args.repeats} passes x {args.queries} queries; peak RSS is process `ru_maxrss`.", "",
            "| Files | Symbols | Cold build | Cold retriever | Incremental build | Incremental retriever | "
            "Search P50 | Search P95 | Search P99 | Context P50 | Tokens | Concurrent QPS | Peak RSS |",
            "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for item in report["sizes"]:
            lines.append(
                f"| {item['indexed_files']} | {item['symbols']} | {item['cold_build_ms']} ms | "
                f"{item['cold_retriever_ms']} ms | {item['incremental_build_ms']} ms | "
                f"{item['incremental_retriever_ms']} ms | {item['search_p50_ms']} ms | "
                f"{item['search_p95_ms']} ms | {item['search_p99_ms']} ms | "
                f"{item['context_p50_ms']} ms | {item['search_mean_tokens']} | "
                f"{item['concurrent_qps']} | {item['peak_after_search_mb']} MB |")
        args.markdown.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps(report["sizes"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
