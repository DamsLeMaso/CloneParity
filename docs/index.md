# CloneParity

Tests pass in your working tree but fail in CI, in a fresh clone or in a coding
agent's worktree. CloneParity reruns the command in fresh checkouts of `HEAD`,
restores your local files and environment variables in controlled
combinations, and reports the small set the command actually needs, with a fix
for each item. Your working tree is never modified.

```bash
uvx cloneparity check -- pytest -q
```

![cloneparity check on the demo project: progress log, then the two required files and their fixes](demo.svg)

## Guides

- [Tests pass locally but fail in CI: find the file you never committed](guides/tests-pass-locally-fail-in-ci.md)
- [A new git worktree is missing .env and local config](guides/worktree-missing-files.md)

## Reference

- [Command line](CLI.md): `check`, `verify`, `list`, options and exit codes
- [MCP server](MCP.md): `cloneparity mcp` for Claude Code, Codex, Cursor and other MCP clients
- [Coding agents](AGENTS.md): AGENTS.md snippet, Agent Skill, `.worktreeinclude`
- [GitHub Action](GITHUB_ACTION.md): run the check on pull requests
- [Validation](VALIDATION.md): measured results on real repositories, reproducible
- [Example report](demo-report.html)

Source, issues and releases: [github.com/DamsLeMaso/CloneParity](https://github.com/DamsLeMaso/CloneParity).
Package: [pypi.org/project/cloneparity](https://pypi.org/project/cloneparity/). MIT license.
