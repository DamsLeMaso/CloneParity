# Scanner review notes

## HARDCODED_SECRET

The catalog scan of `5c7ab10945b5526314820ccdf65b89316adeb857` flagged `tests/test_units.py:49`. This line intentionally supplies a private-key header followed by the invalid body `abc` to the secret detector. It is not a real private key or an authentication credential. Other credential-like values in these tests are synthetic regression fixtures, not production credentials. The tests are retained, and construct synthetic PEM boundaries at runtime rather than storing complete credential-shaped examples in the source. The complete, truncated and prose cases exercise the same inputs and assertions as before. No scanner exclusion or suppression is configured.

## GITHUB_ACTION_UNPINNED

External GitHub Actions in the CI and release workflows and the composite action are pinned to full commit SHAs. Dependabot is configured to propose updates. The local composite action reference `./` is intentionally local.

## DEPENDENCY_LOCKFILE_MISSING

CloneParity has no third-party runtime dependencies. The committed `uv.lock` records the actual runtime dependency graph; `uv lock --check` can verify its consistency. It does not lock the isolated build backend or the separate CI build tools. The public package's Python support and runtime dependency policy are unchanged.

## Reproduction

Run from the repository root with the catalog's pinned scanner version:

```sh
pipx run --spec plugin-scanner==3.62.0 plugin-scanner scan . --min-score 75
```

The HOL workflow uses the catalog's pinned scanner action, a read-only token, and disabled online probing, registry reporting, and automatic submission. A scanner result is not a comprehensive security audit.
