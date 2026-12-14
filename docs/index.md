# CloneParity

**Tests pass locally but fail in CI, a fresh clone or a coding agent's Git worktree?** CloneParity finds and experimentally verifies the local files, directories and environment variables responsible. It can also identify stale state that breaks a command.

## Quick start

Run in your Git repository (Python 3.10+ and Git required):

```bash
uvx cloneparity verify -- npm test
uvx cloneparity check -- npm test
```

Or install with `pipx install cloneparity`. Replace `npm test` with your own trusted command. CloneParity runs commands repeatedly in temporary checkouts; it is not a security sandbox.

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
- [Design, safety and limitations](DESIGN.md)
- [Example report](demo-report.html)

Source, issues and releases: [github.com/DamsLeMaso/CloneParity](https://github.com/DamsLeMaso/CloneParity).
Package: [pypi.org/project/cloneparity](https://pypi.org/project/cloneparity/). MIT license.

[PyPI](https://pypi.org/project/cloneparity/) · [GitHub](https://github.com/DamsLeMaso/CloneParity) · [MCP on Glama](https://glama.ai/mcp/servers/DamsLeMaso/CloneParity)
