# Releasing

A version number published on PyPI can never be used again: check everything
before creating the GitHub release, which publishes at once.

1. In a pull request, set the version in `cloneparity/__init__.py`,
   `pyproject.toml`, `uv.lock`, `server.json` (twice) and
   `.claude-plugin/plugin.json`; the tests check that they agree. Date the
   entry of `CHANGELOG.md` and update the `@vX.Y.Z` of the Action in
   `README.md` and `docs/GITHUB_ACTION.md`.
2. Wait for every CI job: tests on Windows, Linux and macOS, the Action, the
   packages (built, installed and started by `scripts/smoke-package.py`) and
   the container test.
3. Merge, then create the GitHub release `vX.Y.Z` on that commit, with the
   changelog entry as notes. The `Release` workflow checks that tag and version
   agree, publishes on PyPI and, for a stable version, updates the official MCP
   registry.
4. In an empty folder, check what users get:
   `uvx --refresh cloneparity --version`.

A prerelease (`X.Y.ZbN`, `X.Y.Z-beta.N` in `server.json` and `plugin.json`) must
be marked as such on GitHub. `uvx` and `pip` do not install it by default.
