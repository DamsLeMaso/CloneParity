# 2.0 beta candidate checklist

Status: preparation only. No package version, release tag or registry
publication is changed here. A beta is not a stable release.

## Before publishing

- [x] PR #6: exact-head full CI on Windows, Linux and macOS, scanner.
- [ ] PR #7: same full CI after integrating the accepted #6 revision.
- [x] Offline Guardian test: actual CLI subprocess JSON protocol, failed
  test, continuation flag, stale contract, malformed input, missing cleanup.
- [x] Private real-project pilot: repair selected missing file, demonstrate
  improvement by replaying the patch, compare two same-base candidates
  with fixed tests, verify source remains unchanged and temporary files removed.
- [ ] Review docs/ADVANCED.md and existing CLI/MCP compatibility.
- [ ] Align version metadata in package, plugin and registry manifests and
  regenerate lockfile. Check prerelease version syntax for each registry.
- [ ] Candidate packaging CI: build and install wheel and sdist into fresh
  environments using scripts/smoke-package.py. No upload or publication.
- [ ] Review release notes and publish an explicitly prerelease artifact.

## Release limitations

Guardian's real Claude Code and Codex Stop lifecycle has not been validated
in a live session. It remains experimental; offline tests are not proof
of that integration. No agent quota or AI API is required for the CLI core.
Repair generates only a patch for selected missing files; no arbitrary
AI repair or unattended application. Battle compares test results, not
model quality. CloneParity is not an OS sandbox.

## Assurance beta scope

- [ ] Exact final revision CI on supported Windows, Linux and macOS matrix.
- [ ] Validate CLI and MCP snapshot planning/execution, graph inference,
  protected-file audit, regression reduction, scoped performance counters
  and opt-in authenticated receipt cache.
- [ ] Package smoke tests for the new command entry points.
- [ ] Publish reproducible public-project measurements with their scope.

The inference adapters are advisory, not a proof of complete dependency
coverage. Python AST audit produces review signals, not a finding of
malicious intent. Authenticated receipt reuse is opt-in and only valid
under a caller-controlled reproducible-environment contract; it is not
an adversarial security boundary. These limitations are beta scope, not
claims of completed automatic semantic analysis for every language.
