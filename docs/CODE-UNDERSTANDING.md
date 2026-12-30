# Code-understanding engine (experimental)

CloneParity includes a read-only, zero-dependency code-understanding engine for
coding agents. It indexes tracked and non-ignored files, extracts symbols and
imports, builds a file graph, ranks hybrid search results and returns bounded,
progressively detailed context. It never imports or executes the analysed code.

## Modules

| Module | Role |
|---|---|
| `cloneparity/codeparse.py` | Language detection, tokenizer, symbol/signature/import/call extraction. Python uses the standard `ast` module with a bounded syntax-error fallback; JavaScript/TypeScript, Rust, Go, C#, Java, C/C++ use a bounded lexer and declaration recogniser; Markdown headings and text files are indexed. |
| `cloneparity/codeindex.py` | Safe file discovery (`git ls-files -z --cached --others --exclude-standard`), bounded reads, binary/symlink refusal, parse and index caches with reuse of unchanged parsed records, import resolution, weighted import/call graph, iterative cycle detection, architecture summary and bounded recent Git metadata. |
| `cloneparity/astquery.py` | Structural Python AST search with `$name` and `$*name` metavariables, plus bounded token-pattern search for other languages. |
| `cloneparity/codesearch.py` | Tokenisation (snake/camel), BM25F, symbol/path/graph signals, weighted or score-weighted RRF fusion (RRF is the default), repository map, symbol lookup, progressive context, token budgets, deduplication and session-continuity ledger. |
| `cloneparity/codecli.py` | CLI front-end: `map`, `search`, `symbol`, `ast`, `context`. |

### Safety

- No analysed module is imported or executed; parsing is purely syntactic.
- Symlinks, junctions and reparse points are refused, including parent path
  components. Regular files only, with `O_NOFOLLOW` and stamp checks.
- Binary files and files over the configured size/byte limits are skipped.
- Token budgets are clamped (`64..200000`); result limits and map sizes are
  bounded (`max_files` up to 2000, `max_symbols` up to 100, AST matches up to
  200).
- Ambiguous call names defined in more than 8 files do not create cross-file
  call edges, preventing dense meaningless cliques.
- MCP tools are annotated read-only (`readOnlyHint: true`,
  `openWorldHint: false`) and results are advisory navigation, not proof.

## CLI

```bash
cloneparity map --budget 1500
cloneparity search "atomic replace nofollow" --detail signature --limit 5
cloneparity symbol atomic_replace --detail code --budget 1500
cloneparity ast 'return $x + $y' --language python
cloneparity context "fix cache invalidation" --focus engine.py --detail snippets --budget 1200
```

All commands accept `--repo`, repeatable `--include`/`--exclude`, `--json`,
and the search/context commands accept `--fusion rrf|weighted` (default `rrf`), `--language`,
filters (`lang:`, `kind:`, `path:`) and detail levels
`summary|signature|snippet|code`. Exit code `4` reports usage errors.

## MCP tools

The MCP server exposes five read-only tools alongside the existing ones:
`cloneparity_map`, `cloneparity_search`, `cloneparity_symbol`,
`cloneparity_ast`, `cloneparity_context`. Each returns both text content and
`structuredContent`. A `ContextLedger` is bound per MCP session with a
`contextvars.ContextVar`, so repeated code blocks are replaced by a short
"already sent" marker across calls without changing the `call_tool` signature.

## Ranking and budgets

Default `rrf` fusion is score-weighted reciprocal rank fusion (`k = 60`,
signal weights `1.0` BM25F / `0.8` symbols / `0.35` paths / `0.5` graph).
It beat normalized weighted scoring on the independent real-project benchmark
(Recall@5 `0.761` vs `0.728`, MRR `0.817` vs `0.814`, NDCG@10 `0.772` vs
`0.760`, primary@5 `0.968` vs `0.936`). The `weighted` mode remains available
via `--fusion weighted` / the MCP `fusion` parameter and combines:

- BM25F `0.50` (content, path×3, symbol names/qualnames/signatures/docs)
- symbol signal `0.25` (exact/contains name, kind, heading discount)
- path signal `0.10`
- graph signal `0.15` (forward/reverse dependencies, depth 2)
- focus boost `+0.25` when a symbol/path is pinned

Both modes use the same internal signal weights (`0.58` BM25F, `0.27` symbols,
`0.15` paths) to seed graph expansion and give an exact top-level declaration
a small boost. Tokens are estimated honestly as `ceil(chars / 4)`; this is a
deterministic estimator, not a provider tokenizer. Metrics report budget,
tokens used, naive baseline tokens and saved percentage.

`context` returns progressive detail (`map`, `snippets`, `code`, `auto`) and
optionally enriches the response with a repository architecture summary
(directories, hubs, cycles), recent commits and dirty files from read-only Git
inspection, forward/reverse dependency signatures, session continuity from the
active ledger, and `full_code` when a symbol-bounded excerpt is insufficient.
Every section is optional within the token budget and can be disabled.

## Reproducible benchmark

`benchmarks/code_understanding.py` generates synthetic multi-language Git
repositories (500, 1000 and 2000 source modules; the indexed file count is
higher because package markers and a README are added) with planted lookup
tasks, including noisy cross-references where BM25 alone ranks a reference
above the definition. It compares three deterministic local strategies under
identical conditions with interleaved repetitions:

- **A** — no CloneParity: grep-like scan, read top files, retry with the unique
  term when not found.
- **B** — current CloneParity: A plus direct Python dependencies from
  `cloneparity infer --language python --graph`.
- **C** — new engine: progressive `search` (signature) then `symbol` (code).

No LLM provider is used or claimed. Measured on this machine (Python 3.11,
12 tasks per repository, 3 repetitions; `ceil(chars/4)` tokens):

| Repo | Strategy | Success | Mean tokens | Tool calls | Files | Time/query | Index build (cold) | Infer |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| 500 | A | 66.7% | 4329 | 5.17 | 3.42 | 0.012 s | | |
| 500 | B | 66.7% | 5358 | 6.67 | 4.92 | 0.013 s | | |
| 500 | C weighted | 100.0% | 540 | 2.00 | 5.00 | 0.025 s | 2.08 s | 1.45 s |
| 500 | C RRF | 100.0% | 527 | 2.00 | 5.00 | 0.022 s | | |
| 1000 | A | 41.7% | 4341 | 5.42 | 3.42 | 0.021 s | | |
| 1000 | B | 41.7% | 5369 | 6.92 | 4.92 | 0.022 s | | |
| 1000 | C weighted | 100.0% | 542 | 2.00 | 5.00 | 0.058 s | 4.12 s | 3.17 s |
| 1000 | C RRF | 100.0% | 523 | 2.00 | 5.00 | 0.052 s | | |
| 2000 | A | 66.7% | 4319 | 5.17 | 3.42 | 0.040 s | | |
| 2000 | B | 66.7% | 5120 | 6.33 | 4.58 | 0.038 s | | |
| 2000 | C weighted | 100.0% | 537 | 2.00 | 5.00 | 0.127 s | 7.27 s | 4.13 s |
| 2000 | C RRF | 100.0% | 513 | 2.00 | 5.00 | 0.110 s | | |

Memory probe (tracemalloc peak, one task): A/B about 0.1–0.7 MB, C about
0.6–2.8 MB as repositories grow. C reduces tokens by roughly 87–90% versus A/B
while reaching 100% success in 2 tool calls.

Ranking ablation (top-1 accuracy / MRR; recall@5 was 100% everywhere):

| Repo | BM25 only | BM25 + symbol + path | weighted | RRF |
|---|---:|---:|---:|---:|
| 500 | 66.7% / 0.833 | 100% / 1.000 | 100% / 1.000 | 100% / 1.000 |
| 1000 | 41.7% / 0.708 | 100% / 1.000 | 100% / 1.000 | 100% / 1.000 |
| 2000 | 66.7% / 0.833 | 100% / 1.000 | 100% / 1.000 | 100% / 1.000 |

The symbol/path signals recover every top-1 miss of BM25 alone. Weighted and
score-weighted RRF tie on top-1 on this synthetic set; RRF became the default
after the independent real-project benchmark below showed it ahead on recall,
MRR and NDCG. Reproduce with:

```bash
python benchmarks/code_understanding.py \
  --sizes 500 1000 2000 --tasks 12 --repeats 3 \
  --json /tmp/code_understanding.json --markdown /tmp/code_understanding.md
```

## Independent real-project benchmark

`benchmarks/real_projects.py` clones ten pinned open-source repositories at
release tags (Flask, Click, Express, Hono, Gin, ripgrep, jq, Gson, Humanizer,
fmt; 2065 indexed files, 94 concept and symbol tasks written independently of
the engine, 3 interleaved repetitions). It compares BM25 content only, BM25F,
exact symbols, symbol signal, paths, combinations, graph only, weighted, RRF
and a naive grep+read-top-5 baseline, plus the progressive engine workflows
and Python structural AST tasks checked against the standard-library `ast`
oracle. No LLM provider is used or claimed.

Overall ranking (94 tasks, 3 repeats):

| Variant | Recall@5 | Recall@10 | MRR | NDCG@10 | P@5 | Primary@5 | P50 ms | P95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| bm25_content | 0.584 | 0.734 | 0.650 | 0.592 | 0.245 | 0.755 | 0.08 | 0.22 |
| bm25f | 0.620 | 0.759 | 0.708 | 0.630 | 0.253 | 0.798 | 0.06 | 0.21 |
| exact_symbols | 0.202 | 0.213 | 0.175 | 0.182 | 0.043 | 0.202 | 0.01 | 1.55 |
| symbols | 0.651 | 0.762 | 0.675 | 0.629 | 0.253 | 0.798 | 0.11 | 0.98 |
| paths | 0.491 | 0.556 | 0.653 | 0.561 | 0.211 | 0.670 | 0.03 | 0.22 |
| bm25f+symbols | 0.718 | 0.807 | 0.772 | 0.718 | 0.291 | 0.915 | 0.16 | 0.85 |
| bm25f+symbols+paths | 0.738 | 0.808 | 0.806 | 0.745 | 0.302 | 0.915 | 0.17 | 1.03 |
| graph_only | 0.100 | 0.168 | 0.186 | 0.079 | 0.049 | 0.043 | 0.45 | 1.74 |
| weighted | 0.728 | 0.842 | 0.814 | 0.760 | 0.298 | 0.936 | 0.69 | 3.84 |
| rrf | **0.761** | **0.869** | **0.817** | **0.772** | **0.311** | **0.968** | 0.68 | 3.99 |
| grep_read_top5 | 0.538 | 0.742 | 0.525 | 0.524 | 0.211 | 0.723 | 4.11 | 7.75 |

Engine workflows (after dense-array scoring optimization): `search`
(signature, budget 800) primary@5 `0.968`, mean tokens `424`, P50 `0.67 ms`;
`context(auto, budget 1200)` primary@5 `0.936`, mean tokens `1173`, P50
`15.22 ms`; `search + symbol(code)` primary@5 `0.968`, mean tokens `948`;
direct `symbol` on symbol tasks `1.000`. Python structural AST search matched
the independent oracle exactly on all 6 `raise ...` tasks (file-set exact
`1.000`, precision@5 `1.000`, P50 `118 ms`). Remaining misses are mostly
lexical/semantic limits (multilingual converters, tests, terse headers), not
parsing bugs; the ranking was not tuned to this ground truth.

## Scale benchmark (5k / 10k / 50k files)

`benchmarks/scale.py` generates synthetic mixed-language repositories (75%
Python, 15% TypeScript, 5% Go, 5% Rust, with one package-local import per
Python/TypeScript file), runs each size in a separate worker process and
measures cold index+retriever build, cached hit, one-file incremental rebuild,
warm search latency/tokens, context latency/tokens, 8-thread concurrent reads
and peak RSS (`ru_maxrss`). See the committed run log/results in the final
report; representative results on this 4 GB machine (Python 3.11):

| Files | Symbols | Cold build+retriever | Cached build | Incremental build+retriever | Search P50 / P95 | Context P50 | Concurrent QPS | Peak RSS |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 5001 | 27001 | 3.28 s | 0.19 s | 0.81 s | 25.2 / 31.0 ms | 26.6 ms | 28.7 | 225 MB |
| 10001 | 54001 | 10.63 s | 0.37 s | 3.95 s | 72.0 / 88.4 ms | 79.1 ms | 11.2 | 376 MB |
| 50001 | 270001 | 55.15 s | 1.53 s | 17.96 s | 540.6 / 627.1 ms | 571.2 ms | 1.6 | 1590 MB |

The 50k run completed with zero errors in search/context/concurrency (100
search calls, 10 context calls, 50 concurrent calls); mean response tokens were
about 278 for search and 825 for context. Dense float arrays indexed by
path/symbol id (replacing per-query string-keyed dict accumulation in BM25 and
symbol scoring) reduced 50k search from about 1.0 s to about 0.48–0.54 s on the
same repository in profiling and repeated runs. Real bottlenecks identified by
profiling are algorithmic in Python: per-query scoring/sorting over all
candidates, retriever rebuild tokenizing 270k unique symbols after an edit, and
parsing 50k files; not a missing native runtime.

## Rust accelerator decision

No Rust code is added now. The measured Python implementation handles 2000
files in 7.3 s cold, 5001 files in about 3.9 s (after parser/index
optimizations), and 50 001 files in about 65 s cold with 1.6 GB peak RSS and
about 0.48 s per warm search after the dense-array optimization; it answers a
two-call task in 0.13 s on 2000 files. `cargo`/`rustc` are absent from this
environment. Profiling at 50k shows the dominant costs are still algorithmic
in Python (candidate scoring/sorting, retriever rebuild tokenizing unique
symbols, parsing), and the memory headroom on a 4 GB machine is finite; a Rust
extension is only worth considering if a parity-tested bounded tokenizer/BM25
core is later needed for much larger repositories or tighter latency, with a
Python fallback and an identical-token-stream/score/top-k parity matrix on
shared fixtures. Until then, only the Python engine is shipped.

## Limits

- Python AST matching is exact within the standard `ast` model; other
  languages use token/balanced-group patterns, not a full Tree-sitter grammar.
- Dynamic calls, reflection, generated code and external packages are not
  resolved.
- The token estimator is approximate and provider-independent.
- The local benchmark is deterministic retrieval, not an LLM agent trial; no
  provider with usable credentials was available in this environment.
- Windows/macOS runs of the new tools depend on CI; GitHub Actions jobs were
  still queued without runners at the time of writing.
