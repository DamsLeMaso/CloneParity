# Product roadmap: evidence-driven coding workflows

The goal is to reduce real debugging time, not add commands merely to
increase the feature count. These include experimental candidate implementations, not released
features. Each must earn its place through a reproducible use case.
See [Advanced workflows](ADVANCED.md) for Guardian, verified patch handoff
and Agent Battle. Real Claude Code/Codex sessions and cross-platform CI
remain acceptance requirements.

| Priority | Proposal | Acceptance evidence |
| --- | --- | --- |
| P0 | Opt-in agent completion hook | End-to-end tests with Claude Code and Codex; only reviewed commands; bounded attempts; no automatic commit or permission changes; user can disable it. |
| P0 | Verified patch handoff | Test a reviewed patch against its exact base in a private checkout; verify the result independently; detect stale base and patch; do not silently apply it. |
| P0 | Faster large-repository experiments | Benchmark wall time, bytes copied, and number of experiments; maintain secret protection and state isolation; no hardlinks to mutable original files. |
| P1 | Agent A/B comparison | Run two explicit worktrees with the same trusted test contract; distinguish source, environment and local-state differences from confirmed causes. |
| P1 | Regression reduction | Find the smallest experimentally confirmed subset of a proposed change that introduces a failure, even when the changes are not committed. |
| P1 | Portable setup recipe | Propose a setup from project metadata and confirmed missing state, then test it in an independent checkout; never copy credentials. |
| P1 | Evidence replay and stale-result detection | Record test contract, snapshot identity, toolchain facts, outcomes and limitations; reject stale inputs before running a previous proof. A fingerprint is not a signed attestation. |
| P2 | Environment comparison | Record executable identities and relevant variable names without secret values; optionally vary one documented condition at a time; report observations separately from causes. |
| P2 | Build artifact comparison | Compare hashes of explicitly selected outputs; integrate existing diff tools rather than reimplementing format-specific analysis. |
| P2 | Submodules and local UI | Support exact pinned submodule revisions and explicitly approved fetches; make preflight, verification, and evidence readable without knowing CLI syntax. |

## Guardrails

- No cloud service, AI API key or paid dependency required for the local core.
- No execution of unreviewed commands from downloaded reports or untrusted
  repositories. Agent hooks are explicit opt-in, not blanket permission grants.
- A passing test command is scoped evidence, not proof of program correctness.
- No copying secrets, destructive repairs, or committing without authorization.
- Preserve the existing CLI/MCP API and prefer smaller, validated releases.
- Validate on independent Windows, macOS and Linux runners and on at least
  one substantial real-world project. Publish actual timings and failure
  cases rather than fabricated adoption or speedup claims.
