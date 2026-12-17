# Assurance research preview

The aim is not to reinvent every language's build system. CloneParity
should arbitrate reproducibility and evidence across them.

## Prior art and decisions

| Reference | Adopted principle | Not claimed |
|---|---|---|
| [Nx affected](https://nx.dev/docs/features/ci-features/affected), [Pants](https://github.com/pantsbuild/pants) | Reverse transitive dependency impact, conservative fallback | Automatic complete dependency inference |
| [pytest-testmon](https://github.com/tarpas/pytest-testmon) | Future adapters for measured coverage dependencies | Coverage from a declared graph |
| [Bazel remote caching](https://github.com/bazelbuild/remote-apis), [Turborepo environment hashing](https://turborepo.dev/docs/crafting-your-repository/using-environment-variables) | Cache identity must include relevant inputs; never accept an unsigned prior claim | Hermetic cache hits on an arbitrary host |
| [ImpossibleBench](https://github.com/safety-research/impossiblebench), [mutmut](https://github.com/boxed/mutmut) | Protect evaluator inputs; mutation-based test quality is a separate future adapter | Detection of every semantic cheat |
| [Delta debugging](https://www.st.cs.uni-saarland.de/dd/) | Subset/complement experiments plus fresh 1-minimality confirmation | Global minimum or proof of root cause |
| [Hyperfine](https://github.com/sharkdp/hyperfine), [pyperf](https://github.com/psf/pyperf) | Repeated measurements, warmups, raw samples, variance reporting | Statistical significance, CPU/RAM attribution |
| [in-toto](https://github.com/in-toto/attestation) | Separate identity and evidence from trust | Signed attestations |

## Reviewed policy and affected tests

Place a JSON policy **outside** the source repository and review it
independently. Example:

    {
      "schema": 1,
      "base": "FULL_REVIEWED_HEAD_OBJECT_ID",
      "full": ["python", "-m", "unittest", "discover"],
      "protected": ["qa/", "scripts/check.py"],
      "global_inputs": ["shared-config/"],
      "components": {
        "core": {
          "paths": ["src/core/"],
          "command": ["python", "-m", "unittest", "tests.test_core"]
        },
        "api": {
          "paths": ["src/api/"],
          "depends_on": ["core"],
          "command": ["python", "-m", "unittest", "tests.test_api"]
        }
      }
    }

Replace the base placeholder with the independently approved full Git HEAD
object ID. A changed HEAD is refused, even if an agent committed protected
edits before running the plan. Review the new base and update the external
policy only after independent approval. Paths are literal repo-relative
files or directory prefixes ending in /.
No glob or shell interpolation. Matching is conservative case-insensitive.
An optional setup shell string is trusted. Unknown paths, deletions, global
inputs, no affected components or all affected components trigger full
scope. Protected paths block execution entirely until independent review
(e.g. review/commit legitimate test updates, establish a new base).
Built-in rules flag common test, dependency and CI files; explicit custom
paths are necessary for less conventional harnesses. This detects
modifications, not whether an agent cheated. An agent with host access
can change external files; the reviewed hashes are not signatures.

    cloneparity assure --policy /outside/policy.json --plan
    cloneparity assure --policy /outside/policy.json --expect-policy SHA --expect-snapshot SHA

Full tests run by default. Explicit --affected selects the partial
commands if eligible. Partial pass exits 2, not 0, to prevent accidental
full acceptance. Reports can be saved using --report /outside/new.json;
--prior-report compares identity to a previous full claim but always
executes tests again unless --plan. No persistent proof reuse until
hermetic inputs or a separately trusted execution boundary exist.

## Regression Hunter

    cloneparity hunt --plan
    cloneparity hunt --expect-snapshot SHA --max-experiments 30 -- python -m pytest -q

Requires a passing HEAD and failing candidate. Every selected subset is
materialized independently from a private seed; no writes to the source.
Experiments count actual command runs, default two repeats per subset.
Only after fresh confirmation of the subset and all single removals is
1-minimality reported. Budget exhaustion or inconsistent results remain
inconclusive, possibly with suspected paths. Whole-file granularity (maximum 256 changed paths);
not necessarily a globally smallest subset. --failure-contains can
require a literal marker in the redacted output tail, in addition to
matching the candidate exit code. This is not semantic failure identity.

## Performance Guard

    cloneparity perf --plan
    cloneparity perf --expect-snapshot SHA --pairs 5 --threshold-percent 10 -- python benchmark.py

Both versions must pass. Independent checkouts share only a private seed.
Warmup pairs excluded; measured pairs alternate order. Median pair change,
median absolute deviation and raw durations are reported; checkout and
setup duration are not part of the measured command duration. All pair
changes must exceed the threshold in the same direction to report a
slowdown or speedup; mixed results are inconclusive. Very short commands
are rejected by a minimum duration. This is a conservative heuristic, not
a statistical test or a general performance guarantee. CPU/RAM and
language-specific measurements remain future adapters.

## Next acceptance gates

- Public benchmarks with known affected tests, missing edges, deletions,
  flakiness and protected-harness changes; measure missed failures and
  wall time, not only speed.
- Coverage/build-graph adapters (testmon, Nx, .NET project references,
  Cargo metadata) must fail closed on stale or incomplete graphs.
- Persistent caching only with explicit hermetic inputs or separately
  trusted receipts; no cache-as-proof in normal developer shells.
- Independent test manifests, mutation checks, trusted CI integration,
  MCP planning and bounded cancellable execution adapters.
- Publish actual results and limitations, not invented speedups.
