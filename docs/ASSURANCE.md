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
executes tests again unless --plan. Default validation always executes. Explicit authenticated local reuse is
available only under the trust contract described below.

### Protected Python harness audit

When an approved-base policy blocks changes to protected Python files,
the report includes an advisory AST comparison against the exact Git base:
removed test definitions, removed/changed assertions, reduced check count,
new skip/xfail markers, new constant-truthy assertions and empty or
constant-return test definitions. The same compact counts are included in
the MCP assurance plan. Formatting and Python assert failure-message
changes alone do not count as predicate changes. Counts are hints, not a
determination of intent or semantic equivalence. Aliases, runtime test
discovery, helper behavior and other languages can evade these heuristics;
legitimate improvements may also be flagged. Unsupported, stale and
over-budget inputs are explicitly reported. The audit never overrides the
protected-file block. It executes no project code and exposes no assertion
expressions. Limits: 16 Python files, 256 KiB per version, 50,000 AST nodes
and 1,000 check expressions per file. The base is read using literal Git
paths and the working bytes must match the captured SHA-256.

### Authenticated, explicit proof reuse

For a trusted reproducible local environment, `assure` can optionally store
one authenticated full-pass receipt outside the source. Provide
`--proof-cache DIR --cache-key-file KEY --environment-manifest MANIFEST`
with the same reviewed snapshot and policy pins as normal execution.
The cache directory must already exist and be private (mode 0700 on POSIX).
KEY must be a regular, nonlinked file of exactly 32 random bytes
(mode 0600 on POSIX); keep it secret, never commit it. The environment
manifest must describe the actual immutable external toolchain, dependencies,
Git configuration, fixtures and other inputs. Reuse is not suitable for
mutable services, time-dependent or nondeterministic tests.

Fresh successful full runs create a bounded, authenticated receipt, with
default lifetime 900 seconds (maximum 24 hours). Only adding
`--reuse-proof` explicitly allows an exact matching receipt to skip the
command; the result is named `cached_full_pass`, not `full_pass`, and
`executed` is false. Misses execute the reviewed command normally.
Snapshot, policy, scope, command, timeout, repeats, installed CloneParity
source bytes, host/runtime identity, process environment values (keyed
digest only) and external manifest bytes participate in invalidation.
The key, manifest and environment identity are checked again before reuse
or storage. A receipt is never generated for partial, failed or inconclusive
runs. A fresh attempt with the same cache and identity invalidates the
old pass before execution, even if the run later fails or is interrupted.
Use one serialized caller per private cache directory; concurrent writers,
untracked runs without the cache options and rollback of the host clock
or cache files are outside this trust contract.
Unauthenticated or foreign cache files are preserved, not replaced;
delete the one receipt manually to clear it.

This is authentication against accidental corruption and parties who do
not possess the key, **not** protection against a malicious agent with
the same filesystem permissions. No sandbox, external input discovery,
remote attestation or hermeticity is established. The caller must trust
commands, host, key directory, manifest producer and clock. Do not give
an untrusted agent the signing key or use its self-authored manifest as
independent evidence. Without these assumptions, keep the default fresh
validation; unsigned prior reports always remain advisory.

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
a statistical test or a general performance guarantee. CPU and memory
counters are collected when supported: POSIX wait4 CPU and max RSS of the
reaped child/accounted descendants; Windows Job Object CPU and peak
committed memory at command exit. These are different scopes, not a
portable aggregate RAM measurement. Setup and checkout are excluded.
`--resource-guard` also requires a conclusive CPU/memory comparison,
using `--resource-threshold-percent` (default 10). Missing counters,
mixed scope or insufficient CPU time are inconclusive; no estimated
values are substituted. Windows and macOS behavior remains CI-gated.
See [Python resource accounting](https://docs.python.org/3/library/resource.html)
and [Windows Job Object accounting](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_basic_accounting_information).

## Automatic dependency discovery (advisory)

    cloneparity infer --language python --source-root . --source-root src
    cloneparity infer --language dotnet
    cloneparity infer --language dotnet --graph

This reads tracked and non-ignored changed files only, never imports Python
modules, evaluates MSBuild or launches project commands. Python AST import
edges include relative imports, package initializers and all known ambiguous
module owners; common dynamic import/plugin signals are reported. The
default Python import roots are "." and "src"; specify the actual import
roots for a nonstandard layout. Python test paths are conventional naming
hints, not test-discovery results.

The .NET adapter extracts literal and simple wildcard ProjectReference
paths in C#, F# and VB project files, including backslashes and conditional
references as a union. It also recognizes explicit cross-directory Compile,
Content, None, EmbeddedResource, AdditionalFiles and Analyzer inputs. For
wildcard file inputs, the literal directory prefix is conservatively included
without evaluating exclusions. Overlapping owners are reported. This covers
patterns found in Dapper's traversal and StrongName project files.
Conditions, imports, custom targets, nonliteral references, missing
references and shared build files require review. This is not an evaluated
MSBuild graph: generated code and external props/targets may introduce
other edges. No test command is inferred. Glob expansion and linked inputs
have separate hard count limits (2 million candidate checks and 20,000
ownership hints).

Both adapters compute reverse transitive reachability, report missing paths
and keep full validation mandatory, even if no issues are found. Limits:
20,000 scanned files, 64 MiB total, 1 MiB per scanned file, 500,000 edges;
only the first 100 issues are included, with the full count. Unsupported
snapshot layouts and read budgets fail rather than silently omit inputs.
The CLI can optionally expose the adjacency graph (`--graph`), and
`cloneparity_infer` accepts the same opt-in as `graph: true`; by default MCP
returns compact impact data. Source stability is checked using the
existing working-snapshot mechanism, not a filesystem sandbox or lock.

References: [Pants inference limitations](https://www.pantsbuild.org/stable/docs/using-pants/key-concepts/targets-and-build-files),
[Testmon runtime coverage](https://www.testmon.org/),
[MSBuild static graph](https://github.com/dotnet/msbuild/blob/main/documentation/specs/static-graph.md).
Future coverage/evaluated-build adapters should supplement, not overclaim,
this static evidence.

### TypeScript and Rust manifest discovery

    cloneparity infer --language typescript --graph
    cloneparity infer --language rust --graph

TypeScript reads package.json and tsconfig*.json (including JSONC comments
and trailing commas in tsconfig files), declared dependency names, local
package links, project references and config inheritance. It reports
unresolved links and includes overlapping ownership; it does not resolve
source imports, workspace membership, path aliases, exports or conditional
module resolution. Rust reads Cargo.toml path dependencies, including
dev/build/target tables and inherited workspace path dependencies. It
requires Python 3.11+ for the standard-library TOML parser; all other
adapters retain Python 3.10 compatibility. Cargo feature, workspace,
patch/replace and target resolution are not evaluated. Neither adapter
executes a toolchain or claims complete test selection.

See [TypeScript project references](https://www.typescriptlang.org/docs/handbook/project-references.html)
and [Cargo workspaces](https://doc.rust-lang.org/cargo/reference/workspaces.html).
An evaluated compiler/Cargo metadata adapter is a separate future step.

## Opt-in analysis cache

Python cache misses now also reuse per-file syntax facts where possible:
see [incremental inference](INCREMENTAL-INFERENCE.md). All edges are
resolved afresh after edits, additions, removals and source-root changes.

    cloneparity infer --language python --cache-dir /outside/existing-cache-directory

The directory must be outside the source. It holds a single
`cloneparity-graph-v1.json` slot (maximum 16 MiB), replaced atomically.
A new input identity replaces the old graph; there is no growing history.
The key includes every scanned path and file byte, language, import roots,
Python runtime and the exact installed parser/cache implementation bytes.
An unchanged graph can be reused even when non-manifest implementation
files change; ownership and impact are recomputed for the current snapshot.
The implementation still reads all scanned inputs to hash them, so savings
must be measured end-to-end. A corrupt recognized entry is recomputed;
unrecognized, linked or oversized entries are preserved. Remove the single
cache file manually to clear it. Cache files contain path and diagnostic
metadata, not source contents. Use a private, trusted directory, not shared
agent-writable state. Checksums detect corruption, not malicious authorship.
MCP inference remains read-only and does not use this cache.
No test execution or pass verdict is ever cached by this adapter.

## Initial public-code measurement

On Linux/Python 3.13, the 18 Python modules of Requests 2.32.5 were read from
its installed distribution and every Git blob hash matched the upstream
`v2.32.5` tree. Graph construction found 72 edges and two dynamic-import
warnings. A hypothetical change to models.py affected all 18 modules
through package initialization/import dependencies: no test-saving claim.
Median parser time 31.418 ms across 20 measured runs after one warmup
(28.217–81.059 ms range). This excludes file I/O, Git and test execution.
The earlier static parser and the current parser share identical Python
inference logic. See [Requests](https://github.com/psf/requests/tree/v2.32.5).

## Next acceptance gates

- Public benchmarks with known affected tests, missing edges, deletions,
  flakiness and protected-harness changes; measure missed failures and
  wall time, not only speed.
- Coverage/build-graph adapters (testmon, Nx, .NET project references,
  Cargo metadata) must fail closed on stale or incomplete graphs.
- Persistent caching only with explicit hermetic inputs or separately
  trusted receipts; no cache-as-proof in normal developer shells.
- Independent test manifests, mutation checks and trusted CI integration.
  MCP snapshot proof now uses explicit reviewed contracts and cooperative
  process cancellation; other execution workflows remain CLI-only.
- Publish actual results and limitations, not invented speedups.

## Opt-in shared-seed component batches

`assure --affected --jobs 2` (range 1–4) uses one private Git seed for
all reviewed affected commands, while every repeat gets its own independent
object-copy or transport checkout. Default execution is unchanged. No
checkout or test verdict is reused. The scheduler checks snapshot and policy
before and after each bounded wave, stops launching new work on stale
inputs, and cancels outstanding commands on interruption. Git preparation
is still cooperative, not hard-cancelled. Reports show actual completed
runs, seed count, cleanup and elapsed wall time. A successful batch still
returns partial_pass / exit 2, never full acceptance. Full fallback runs
the ordinary full test even when --jobs is supplied.

Use only for explicitly independent, trusted commands and setup steps.
Commands may share host services, caches and external state; this is not
an isolation boundary or a distributed executor. Concurrent checkout
creation and test CPU/memory may compete, so parallelism is capped at four
and requires opt-in. Measure total wall time and resources on your workload;
no universal speedup is claimed.

### Controlled real-project scheduler measurement

The exact tested scheduler module was exercised locally with Git transport
checkouts of NetworkX 3.6.1 and three independent real test suites, without
executing the full assure code path. Run from an environment with the
CloneParity source installed/on PYTHONPATH, NetworkX and pytest available:

    python benchmarks/parallel_scheduler_git.py

Linux, Python 3.13, four CPU quota cores; two completed observations per
mode, source unchanged, all 53 + 137 + 72 = 262 tests passed per observation.
The first invocation was interrupted by the tool's outer deadline after
four observations; the remaining two were measured using a fresh identical
fixture, not counted as successful interrupted runs.

| Mode | Samples (seconds) | Median |
| --- | --- | ---: |
| Separate seeds, serial | 12.8870, 12.9784 | 12.9327 |
| Shared seed, serial | 10.4147, 11.3225 | 10.8686 |
| Shared seed, 3 workers | 4.3162, 4.5440 | 4.4301 |

Observed 2.92x wall-time ratio between separate serial and shared parallel
in this controlled transport experiment. These timings include Git setup,
checkout, tests and cleanup, but not CloneParity snapshot/overlay/policy
processing or its default object-copy path. Two observations are not a
statistical or production performance guarantee. A separate benchmark,
`python benchmarks/parallel_assurance.py --repeats 2`, exercises the
actual assurance CLI, with a declared fixture policy, on the same suites.
Its timings must be obtained independently; no values are claimed here.

The CI package job retains the successfully smoke-tested candidate wheel,
sdist, source archive, exact commit/tree IDs and SHA-256 manifest for seven
days. This is not a public release or signed artifact attestation.

### Additional Python review signals

The AST audit reports new tautological conditions, identical assertion
operands, mock/patch calls and result overrides, broad exception expectations,
swallowed exceptions, unconditional early return before a direct check, and
constant-disabled check branches. Existing identical signals do not count as
new. No expression is evaluated; only bounded syntax patterns are inspected.
Legitimate mocking and exception tests may be flagged. This is neither
semantic equivalence nor evidence of intent. Counts are advisory and never
override the protected-path refusal.

### Resource-aware worker selection

For an explicitly independent affected batch, `--jobs auto` selects at
most four workers using CPU affinity/count, visible Linux cgroup v2 CPU
quotas, Linux available-memory/headroom observations where available,
temporary-volume free space, and caller-supplied memory/disk budgets.

    cloneparity assure --repo /path/to/repo --policy /trusted/policy.json \
      --affected --jobs auto --worker-memory-mib 512 --memory-budget-mib 2048 \
      --worker-disk-mib 512 --disk-budget-mib 2048 --plan

The four MiB inputs are explicit estimates and budgets; reserve shared
seed, controller, OS and other applications' overhead before setting them.
Review the normal policy/snapshot pins, then supply those pins for execution.
Capacity is sampled again on execution, not assumed from the plan.
If even one worker does not fit the estimates, or free disk cannot be
read, the affected batch refuses before creating a seed. Unknown memory
observations (including non-Linux hosts) use only the explicit memory
budget. Linux cgroup detection is best effort for the conventional v2
mount and visible ancestors; custom mounts and v1 are not detected.

This is preflight sizing, not a hard memory/disk/CPU limit or dynamic
throttling. Commands may exceed estimates; capacity may change mid-run.
Manual jobs and ordinary full-fallback semantics are unchanged. Use
an isolated resource-limited runner for hard enforcement. No change
to acceptance: successful affected runs remain partial, exit 2.

Local Linux integration: CPU quota detected at 4 logical CPUs, observed
memory headroom 3533 MiB and temporary disk free space 30540 MiB.
With explicit 2048 MiB budgets and 512 MiB/worker estimates, the planner
selected four workers for ten tasks. Fixture tests also exercised
ancestor quota/memory constraints and refusal on insufficient resources.
These are capacity observations, not measured per-worker consumption.

References: Python os.cpu_count/process_cpu_count/sched_getaffinity
(https://docs.python.org/3/library/os.html) and Linux cgroup v2
(https://docs.kernel.org/admin-guide/cgroup-v2.html).
