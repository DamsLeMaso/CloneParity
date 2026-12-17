# Observed test impact (experimental)

The coverage-plan command ranks pytest node IDs using per-test baseline
execution contexts from Coverage.py and pytest-cov. This complements static
dependency graphs; it does not replace the independently reviewed full gate.

Collect a passing baseline and a complete inventory on a trusted runner.
Use pytest --cov-context=test with pytest-cov, then coverage json
--show-contexts. Generate the external JSON manifest with schema 1, base
(the exact baseline Git commit), coverage_sha256 (SHA-256 of exact report
bytes), and tests (object mapping collected pytest node IDs to positive
duration estimates in milliseconds, or null). Independently pin the
manifest SHA-256. A digest binds bytes, not the truth of their origin.
The policy, baseline inventory and coverage must not be candidate-controlled.

    cloneparity coverage-plan --repo /runner/repo --candidate FULL_OID \
      --policy /trusted/policy.json --expect-policy SHA256 \
      --coverage /trusted/coverage.json --manifest /trusted/inventory.json \
      --expect-manifest SHA256

Exit 2 is intentional: this is planning, never validation. It uses exact
committed deltas, no project execution, no shell command construction.
Run the priority IDs as a reviewed argument vector after pytest's -- option
terminator for early feedback (never shell-interpolate test IDs), and retain
full validation for acceptance. Shared/unknown contexts, missing data,
deletions, protected inputs and output truncation are explicitly reported.
File-level ranking is based on number of changed files observed, then
known duration, then node ID. Even a plan with no fallback reason does
not prove all relevant tests were selected. The 32 MiB report limit may
require focused coverage exports; omitted files force an explicit warning.

## Real-project controlled benchmark

Reproduce on an installed NetworkX 3.6.1 (three changed source blobs
verified against the upstream tag), pytest 9.0.2, pytest-cov 7.0.0 and
coverage 7.13.3:

    python benchmarks/coverage_networkx.py --repeats 1

The benchmark copies the installed package into a disposable Git fixture,
collects and runs 262 actual upstream tests in three algorithm suites,
captures per-test coverage, and injects three separate faults. Each
candidate is compared with the same suite's full run. It does not claim
coverage of the entire NetworkX project. It checks missed failure node IDs.

Local Linux / Python 3.13.5, one measured pair per fault:

| Changed module | Prioritized / 262 | Full failures | Priority failures | Full s | Priority s |
| --- | ---: | ---: | ---: | ---: | ---: |
| connected | 18 | 11 | 11 | 3.744 | 2.997 |
| unweighted | 34 | 7 | 7 | 3.197 | 2.887 |
| breadth_first_search | 21 | 13 | 13 | 3.501 | 2.727 |

All 31 observed failure IDs matched. All three plans also reported shared
or unknown context. Planning took 11–40 ms, excluding reading files.
The 2.17 MB focused report was generated from a passing baseline; report
collection overhead is not included in the paired timings. The time
savings are modest (roughly 10–22% on these short suites, excluding
planning), not equivalent to the reduction in test count. No statistical
or universal missed-failure claim follows from three controlled faults.
Do not enable test omission in required CI based on this benchmark.

References: https://pytest-cov.readthedocs.io/en/latest/contexts.html
and https://coverage.readthedocs.io/en/latest/commands/cmd_json.html.
