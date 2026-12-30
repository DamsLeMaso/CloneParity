# Code-understanding engine (experimental)

CloneParity includes a read-only, zero-dependency code-understanding engine for
coding agents. It indexes tracked and non-ignored files, extracts symbols and
imports, builds a file graph, ranks hybrid search results and returns bounded,
progressively detailed context. It never imports or executes the analysed code.

## Modules

| Module | Role |
|---|---|
| `cloneparity/codeparse.py` | Language detection, tokenizer, symbol/signature/import/call extraction. Python uses the standard `ast` module; JavaScript/TypeScript, Rust, Go, C#, Java, C/C++ use a bounded lexer and declaration recogniser; Markdown headings and text files are indexed. |
| `cloneparity/codeindex.py` | Safe file discovery (`git ls-files -z --cached --others --exclude-standard`), bounded reads, binary/symlink refusal, parse and index caches, import resolution and weighted import/call graph. |
| `cloneparity/astquery.py` | Structural Python AST search with `$name` and `$*name` metavariables, plus bounded token-pattern search for other languages. |
| `cloneparity/codesearch.py` | Tokenisation (snake/camel), BM25F, symbol/path/graph signals, weighted or score-weighted RRF fusion, repository map, symbol lookup, progressive context, token budgets, deduplication ledger. |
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
and the search/context commands accept `--fusion weighted|rrf`, `--language`,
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

Default `weighted` fusion combines normalised signals:

- BM25F `0.50` (content, path×3, symbol names/qualnames/signatures/docs)
- symbol signal `0.25` (exact/contains name, kind, heading discount)
- path signal `0.10`
- graph signal `0.15` (forward/reverse dependencies, depth 2)
- focus boost `+0.25` when a symbol/path is pinned

`rrf` is score-weighted reciprocal rank fusion (`k = 60`, weights
`1.0 / 0.8 / 0.35 / 0.5`). Tokens are estimated honestly as `ceil(chars / 4)`;
this is a deterministic estimator, not a provider tokenizer. Metrics report
budget, tokens used, naive baseline tokens and saved percentage.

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
score-weighted RRF tie on top-1 here; weighted stays the default because it is
slightly faster on these runs. Reproduce with:

```bash
python benchmarks/code_understanding.py \
  --sizes 500 1000 2000 --tasks 12 --repeats 3 \
  --json /tmp/code_understanding.json --markdown /tmp/code_understanding.md
```

## Rust accelerator decision

No Rust code is added now. The measured Python implementation handles 2000
files in 7.3 s cold (and much less with the in-memory cache) and answers a
two-call task in 0.13 s; the benchmark shows no bottleneck that would justify a
second implementation and a build toolchain (`cargo`/`rustc` are absent from
this environment). If profiling on real large repositories later identifies
tokenisation or BM25 scoring as dominant, those bounded functions are the
candidates for an optional extension with a Python fallback and a parity
matrix (identical token stream, document frequencies, BM25 scores and top-k
ordering on shared fixtures). Until then, only the Python engine is shipped.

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
