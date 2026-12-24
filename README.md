# CloneParity

<!-- mcp-name: io.github.DamsLeMaso/cloneparity -->

[![PyPI](https://img.shields.io/pypi/v/cloneparity)](https://pypi.org/project/cloneparity/) [![Python](https://img.shields.io/pypi/pyversions/cloneparity)](https://pypi.org/project/cloneparity/) [![CI](https://github.com/DamsLeMaso/CloneParity/actions/workflows/ci.yml/badge.svg?branch=main&event=push)](https://github.com/DamsLeMaso/CloneParity/actions/workflows/ci.yml) [![HOL Plugin Scanner](https://github.com/DamsLeMaso/CloneParity/actions/workflows/hol-plugin-scanner.yml/badge.svg?branch=main&event=push)](https://github.com/DamsLeMaso/CloneParity/actions/workflows/hol-plugin-scanner.yml) [![Listed on mcpservers.org](https://mcpservers.org/badge.svg)](https://mcpservers.org/servers/damslemaso/cloneparity) [![Glama MCP server score](https://glama.ai/mcp/servers/DamsLeMaso/CloneParity/badges/score.svg)](https://glama.ai/mcp/servers/DamsLeMaso/CloneParity)

**Tests pass locally but fail in CI, a fresh clone, or an AI coding agent's Git worktree?**

CloneParity finds the local files, directories and environment variables a command needs. It reruns the command in clean checkouts, isolates a small set of causes and verifies them experimentally. It can also find stale local state that breaks an otherwise passing command.

[Documentation](https://damslemaso.github.io/CloneParity/) · [MCP setup](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/MCP.md) · [Real-world validation](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/VALIDATION.md) · [Example report](https://damslemaso.github.io/CloneParity/demo-report.html) · [Releases](https://github.com/DamsLeMaso/CloneParity/releases)

## Try it

In your Git repository, with your own test or build command ([uv](https://docs.astral.sh/uv/), Python 3.10+ and Git required):

```bash
uvx cloneparity check -- npm test
```

It tells you which files or variables a fresh clone is missing, proves it by running the command with and without them, and suggests how to fix it. Your files are not modified. The command runs several times: use one you trust.

To install it: `pipx install cloneparity` or `pip install cloneparity`. No third-party runtime dependencies; Windows, Linux and macOS.

![Real demo: CloneParity isolates two required files and reports suggested fixes](https://raw.githubusercontent.com/DamsLeMaso/CloneParity/main/docs/demo.svg)

A real run from [the demo project](https://github.com/DamsLeMaso/CloneParity/blob/main/examples/demo.py). It tested and left out unrelated files, and withheld a secret-looking .env file.

## Commands

| Command | Purpose |
| --- | --- |
| `cloneparity check -- pytest -q` | Find and confirm what is missing. |
| `cloneparity verify -- pytest -q` | Quick yes or no: does a fresh clone pass? (one or two runs) |
| `cloneparity list` | List what a fresh clone lacks, without running anything. |

Useful options:

```bash
cloneparity check --setup "npm ci" --exclude node_modules -- npm test   # install in each checkout
cloneparity check --isolate-env -- make test                            # look for environment variables too
cloneparity check --html report.html -- pytest                          # also --markdown and --json
```

[All options and exit codes](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/CLI.md).

**In the 2.0 beta (this source tree, not yet on PyPI):**

- `cloneparity -- npm test` is short for `check`, and `cloneparity` alone suggests a command for your project.
- `cloneparity check --fix -- npm test` also stages the missing files that belong in the repository and lists local ones in `.worktreeinclude`. It never commits, deletes or stages a secret-looking file, and prints how to undo.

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

The [MCP server](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/MCP.md) exposes three tools: verify, check and list. See the [Agent Skill](https://github.com/DamsLeMaso/CloneParity/tree/main/skills/cloneparity), [plugin installation and client configurations](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/MCP.md) and [AGENTS.md guidance](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/AGENTS.md) for Claude Code, Codex, OpenCode and Cursor. A real diagnostic has been demonstrated with Codex CLI; see the validation notes for the limits of other client testing.

Registered in the [official MCP Registry](https://registry.modelcontextprotocol.io/) as `io.github.DamsLeMaso/cloneparity` and listed on [Glama](https://glama.ai/mcp/servers/DamsLeMaso/CloneParity).

## GitHub Action

```yaml
- uses: DamsLeMaso/CloneParity@v1.2.0
  with:
    mode: verify
    command: python -m pytest -q
```

See [Action inputs, outputs and CI examples](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/GITHUB_ACTION.md).

## Evidence

- Eight replayed public bug cases, plus two manual public reproductions. Four additional scripted cases have not been executed.
- Ten synthetic benchmark scenarios across Python, Node.js, Rust, .NET and Java passed in the documented Windows run. Missing toolchains are skipped in other runs.
- The published v1.2.0 passed all nine CI jobs across Windows, Linux and macOS.
- The HOL 3.62.0 source scan scored [100/100 with zero findings](https://github.com/DamsLeMaso/CloneParity/actions/runs/49309214885) on commit `05dffd8` (2026-12-14); this is a static scanner result, not a security certification.

See [the full validation record](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/VALIDATION.md) for exact commits, timing, reproducible cases and limitations. [Release CI](https://github.com/DamsLeMaso/CloneParity/actions/runs/49240940020).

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

**Experimental commands** (2.0 beta): saved project configuration, checking uncommitted changes, agent hooks, patch verification and affected-test planning. You do not need them to use `check` and `verify`. See [guided workflows](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/WORKFLOWS.md), [advanced workflows](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/ADVANCED.md), [assurance preview](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/ASSURANCE.md) and the [beta checklist](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/BETA-CHECKLIST.md).

**Related tools:** [how CloneParity differs](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/DESIGN.md#related-tools) from worktree-copy tools, CI emulators, file-access tracers and input reducers.

## Learn more

- [Tests pass locally but fail in CI](https://damslemaso.github.io/CloneParity/guides/tests-pass-locally-fail-in-ci.html)
- [A new worktree is missing local config](https://damslemaso.github.io/CloneParity/guides/worktree-missing-files.html)
- [Report a reproducible issue](https://github.com/DamsLeMaso/CloneParity/issues/new)

## Development

```bash
python -m unittest discover -s tests -v
python benchmarks/run.py --markdown bench.md
```

[Contributing](https://github.com/DamsLeMaso/CloneParity/blob/main/CONTRIBUTING.md) · [Changelog](https://github.com/DamsLeMaso/CloneParity/blob/main/CHANGELOG.md).

## License

[MIT](https://github.com/DamsLeMaso/CloneParity/blob/main/LICENSE). PyPI download counts include automated installs and are not unique users: [download statistics](https://pepy.tech/projects/cloneparity).
