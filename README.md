# CloneParity

<!-- mcp-name: io.github.DamsLeMaso/cloneparity -->

[![PyPI](https://img.shields.io/pypi/v/cloneparity)](https://pypi.org/project/cloneparity/) [![Python](https://img.shields.io/pypi/pyversions/cloneparity)](https://pypi.org/project/cloneparity/) [![CI](https://github.com/DamsLeMaso/CloneParity/actions/workflows/ci.yml/badge.svg?branch=main&event=push)](https://github.com/DamsLeMaso/CloneParity/actions/workflows/ci.yml)

**Your tests pass. Then a teammate clones the repository, CI runs, or Claude Code opens a new worktree, and they fail.**

Something they need exists only on your computer: a file Git ignores, one you never added, a variable in your shell. CloneParity finds exactly what, and proves it by running your command with and without it.

```bash
uvx cloneparity check
```

It uses your project's usual test command and tells you which. To choose it: `uvx cloneparity check -- npm run build`. You need Git, Python 3.10+ and [uv](https://docs.astral.sh/uv/) (or `pipx install cloneparity`). Works on Windows, Linux and macOS, with no other dependency.

![CloneParity finds the two files that a fresh clone lacks, shows the error and how to fix it](https://raw.githubusercontent.com/DamsLeMaso/CloneParity/main/docs/demo.svg)

*A real run of [the demo project](https://github.com/DamsLeMaso/CloneParity/blob/main/examples/demo.py). It has six local files: CloneParity names the two that matter and never copies its `.env`.*

Everything runs in temporary clones, so your folder is left alone. Your command runs several times: use one you trust.

## What should I put in `.worktreeinclude`?

Claude Code and other coding agents work in new Git worktrees, which lack your ignored files. `.worktreeinclude` lists the ones to copy, but nothing tells you which. Let CloneParity find them and write the list:

```bash
uvx cloneparity check --write-worktreeinclude -- npm test
```

Only files that your command was shown to need are added. Files that look like secrets are never added; CloneParity names the one your tests seem to ask for, and you decide.

## Commands

| I want to | Command |
| --- | --- |
| Find what is missing with the project's usual test command | `cloneparity check` |
| Find what is missing with another command | `cloneparity check -- pytest -q` |
| Let it stage the missing files (it never commits) | `cloneparity check --fix -- pytest -q` |
| Know quickly if a fresh clone passes | `cloneparity verify -- pytest -q` |
| List what a fresh clone lacks, without running anything | `cloneparity list` |
| Install dependencies in each clone first | `cloneparity check --setup "npm ci" --exclude node_modules -- npm test` |
| Test environment variables too | `cloneparity check --isolate-env -- make test` |
| Save a report to share | `cloneparity check --html report.html -- pytest` |

[All options and exit codes](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/CLI.md) · [Example report](https://damslemaso.github.io/CloneParity/demo-report.html)

## What it finds

| Local state | Example | Suggested fix |
| --- | --- | --- |
| Ignored or untracked file | Local config, fixture, missing source module | Copy or commit |
| Uncommitted edit or deletion | A fix that exists only locally | Commit |
| Generated output or dependencies | `dist/`, `node_modules/`, `.venv/` | Build or install |
| Missing directory | An ignored output folder | Create directory |
| Environment variable | A local shell setting (opt-in isolation) | Set environment |
| Local pollution | A stale artifact or abandoned test | Review cleanup hint |

`check` can also find both required and breaking items in the same repository. It confirms results by repeating experiments; a flaky or unexplained result is reported as unconfirmed or inconclusive rather than proven.

[Full diagnostic examples, including mixed dependencies and pollution](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/DESIGN.md#diagnostic-examples).

## For coding agents

Use CloneParity before an agent claims its tests pass, or when tests fail only in a new worktree. It can generate `.worktreeinclude` entries from confirmed findings (opt-in).

Install the MCP server directly (requires uv):

```bash
claude mcp add cloneparity -- uvx cloneparity mcp
codex mcp add cloneparity -- uvx cloneparity mcp
```

The [MCP server](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/MCP.md) lets the agent verify, check and list; its other tools are experimental. It also exposes an experimental, read-only [code-understanding engine](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/CODE-UNDERSTANDING.md) (repository map, hybrid search, symbols, AST patterns and budgeted context with architecture/cycles, recent Git changes and session continuity) as five MCP tools and CLI commands (`map`, `search`, `symbol`, `ast`, `context`); it is benchmarked on ten pinned open-source projects (94 independent tasks, 11 retrieval variants, AST oracle) and at 5k/10k/50k files. See the [Agent Skill](https://github.com/DamsLeMaso/CloneParity/tree/main/skills/cloneparity), [plugin installation and client configurations](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/MCP.md) and [AGENTS.md guidance](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/AGENTS.md) for Claude Code, Codex, OpenCode and Cursor. A real diagnostic has been demonstrated with Codex CLI; see the validation notes for the limits of other client testing.

Registered in the [official MCP Registry](https://registry.modelcontextprotocol.io/) as `io.github.DamsLeMaso/cloneparity` and listed on [Glama](https://glama.ai/mcp/servers/DamsLeMaso/CloneParity).

## GitHub Action

```yaml
- uses: DamsLeMaso/CloneParity@v2.2.0
  with:
    mode: verify
    command: python -m pytest -q
```

See [Action inputs, outputs and CI examples](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/GITHUB_ACTION.md).

## Does it really work?

It was replayed on eight public bugs from real projects, and on ten test scenarios in Python, Node.js, Rust, .NET and Java. Every release runs its tests on Windows, Linux and macOS. The [validation record](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/VALIDATION.md) gives the exact commits, timings, how to reproduce them, and what was not tested.

## How it works

CloneParity compares a clean checkout of HEAD with one containing your local state, reduces the difference to the items that matter, then runs again to confirm them. A confirmed set is 1-minimal: every item in it is necessary, though a smaller set may exist. Suggested fixes are hints, not proven repairs.

[Algorithm and design details](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/DESIGN.md#how-it-works).

## Safety

By default, CloneParity works in independent temporary checkouts and withholds secret-looking files. It does not modify the source repository itself except when you explicitly opt in to an operation. Your command can still write outside the checkout, access the network, or read files available to your user account. Secret detection and redaction are heuristic; review reports before sharing.

[Safety model and exceptions](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/DESIGN.md#safety) · [Report a vulnerability](https://github.com/DamsLeMaso/CloneParity/blob/main/SECURITY.md).

## Limitations

External services and toolchains are not reproduced automatically, submodule contents are not restored, and mixed or nondeterministic failures may remain inconclusive. Use `--sibling` for supported neighboring repositories, or `--setup` to install dependencies.

[Complete limitations](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/DESIGN.md#limitations).

## More

**Experimental commands** (they may change in any release): saved project configuration, checking uncommitted changes, agent hooks, patch verification and affected-test planning. You do not need them to use `check` and `verify`. See [guided workflows](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/WORKFLOWS.md), [advanced workflows](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/ADVANCED.md) and the [assurance preview](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/ASSURANCE.md).

**Related tools:** [how CloneParity differs](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/DESIGN.md#related-tools) from worktree-copy tools, CI emulators, file-access tracers and input reducers.

## Learn more

- [Tests pass locally but fail in CI](https://damslemaso.github.io/CloneParity/guides/tests-pass-locally-fail-in-ci.html)
- [A new worktree is missing local config](https://damslemaso.github.io/CloneParity/guides/worktree-missing-files.html)
- [Report a reproducible issue](https://github.com/DamsLeMaso/CloneParity/issues/new)

## Development

```bash
python tests/parallel.py
python benchmarks/run.py --markdown bench.md
```

[Contributing](https://github.com/DamsLeMaso/CloneParity/blob/main/CONTRIBUTING.md) · [Changelog](https://github.com/DamsLeMaso/CloneParity/blob/main/CHANGELOG.md).

## License

[MIT](https://github.com/DamsLeMaso/CloneParity/blob/main/LICENSE). PyPI download counts include automated installs and are not unique users: [download statistics](https://pepy.tech/projects/cloneparity).

[![HOL Plugin Scanner](https://github.com/DamsLeMaso/CloneParity/actions/workflows/hol-plugin-scanner.yml/badge.svg?branch=main&event=push)](https://github.com/DamsLeMaso/CloneParity/actions/workflows/hol-plugin-scanner.yml) [![Listed on mcpservers.org](https://mcpservers.org/badge.svg)](https://mcpservers.org/servers/damslemaso/cloneparity) [![Glama MCP server score](https://glama.ai/mcp/servers/DamsLeMaso/CloneParity/badges/score.svg)](https://glama.ai/mcp/servers/DamsLeMaso/CloneParity)
