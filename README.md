# CloneParity

<!-- mcp-name: io.github.DamsLeMaso/cloneparity -->

[![PyPI](https://img.shields.io/pypi/v/cloneparity)](https://pypi.org/project/cloneparity/) [![Python](https://img.shields.io/pypi/pyversions/cloneparity)](https://pypi.org/project/cloneparity/) [![CI](https://github.com/DamsLeMaso/CloneParity/actions/workflows/ci.yml/badge.svg?branch=main&event=push)](https://github.com/DamsLeMaso/CloneParity/actions/workflows/ci.yml) [![HOL Plugin Scanner](https://github.com/DamsLeMaso/CloneParity/actions/workflows/hol-plugin-scanner.yml/badge.svg?branch=main&event=push)](https://github.com/DamsLeMaso/CloneParity/actions/workflows/hol-plugin-scanner.yml) [![Listed on mcpservers.org](https://mcpservers.org/badge.svg)](https://mcpservers.org/servers/damslemaso/cloneparity) [![Glama MCP server score](https://glama.ai/mcp/servers/DamsLeMaso/CloneParity/badges/score.svg)](https://glama.ai/mcp/servers/DamsLeMaso/CloneParity)

**Tests pass locally but fail in CI, a fresh clone, or an AI coding agent's Git worktree?**

CloneParity finds the local files, directories and environment variables a command needs. It reruns the command in clean checkouts, isolates a small set of causes and verifies them experimentally. It can also find stale local state that breaks an otherwise passing command.

[Documentation](https://damslemaso.github.io/CloneParity/) · [MCP setup](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/MCP.md) · [Real-world validation](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/VALIDATION.md) · [Example report](https://damslemaso.github.io/CloneParity/demo-report.html) · [Releases](https://github.com/DamsLeMaso/CloneParity/releases)

## Install

> **2.0 beta candidate:** this source tree contains the experimental 2.0.0b1
> release. Until that prerelease is published and validated, the unversioned
> install below continues to select the stable release. After publication,
> explicitly opt in with `pip install cloneparity==2.0.0b1` or
> `uvx --from cloneparity==2.0.0b1 cloneparity --help`.
> The beta plugin manifest pins the beta package and requires it to exist
> on PyPI. The public MCP registry listing stays on the stable release.
> See the [beta checklist](docs/BETA-CHECKLIST.md) for validation limits.

Run from the root of your Git repository with [uv](https://docs.astral.sh/uv/):

```bash
uvx cloneparity verify -- npm test  # does a fresh checkout pass?
uvx cloneparity check -- npm test   # if it fails, isolate the missing state
```

Or install with `pipx install cloneparity` (or `pip install cloneparity`). Replace `npm test` with your own test or build command. Requires Python 3.10+ and Git; no third-party runtime dependencies. Supports Windows, Linux and macOS.

**Use trusted commands only.** `check` executes the command multiple times. CloneParity isolates Git state, not the operating system; it is not a security sandbox.

![Real demo: CloneParity isolates two required files and reports suggested fixes](https://raw.githubusercontent.com/DamsLeMaso/CloneParity/main/docs/demo.svg)

A real run from [the demo project](https://github.com/DamsLeMaso/CloneParity/blob/main/examples/demo.py). It tested and left out unrelated files, and withheld a secret-looking .env file.

## Usage

| Command | Purpose |
| --- | --- |
| `cloneparity verify -- pytest -q` | Fast fresh-checkout check (one or two runs). |
| `cloneparity check -- pytest -q` | Find and confirm the local state responsible. |
| `cloneparity list` | Inventory what a fresh checkout lacks without running a command. |

```bash
cloneparity check --setup "npm ci" --exclude node_modules -- npm test
cloneparity check --isolate-env -- make test
cloneparity check --write-worktreeinclude -- pytest
```

Reports: Markdown, JSON and HTML. See [all CLI options and exit codes](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/CLI.md).

## Guided diagnostics (experimental, unreleased)

Configure once, then reuse the reviewed test command:

```bash
cloneparity doctor --summary
cloneparity init --dry-run      # preview detected configuration
cloneparity init               # write cloneparity.json (no tests run)
cloneparity run --plan          # review the configured command
cloneparity run                # test fresh HEAD, diagnose if broken
cloneparity agents --install   # opt-in AGENTS.md / CLAUDE.md guidance
cloneparity prove --against-head # test current changes before committing
```

Explicit commands still work without configuration:

```bash
cloneparity doctor              # inspect; no tests run
cloneparity doctor --run        # explicitly run a uniquely detected project
cloneparity gate -- npm test    # verify, then diagnose failures
cloneparity compare /path/to/first /path/to/second
cloneparity gui                 # optional read-only desktop interface
```

[Product roadmap](docs/ROADMAP.md) · [Guided workflows and setup verification](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/WORKFLOWS.md). Review detected commands before executing. The new workflows are CLI-first.

## Advanced workflows (experimental, unreleased)

- `cloneparity guardian`: preview a reviewed Stop hook for Claude Code or Codex.
  Use `--install --target claude` or `--install --target codex` to create a
  new project-local settings file, never overwrite one.
- `cloneparity verify-patch`: test a reviewed patch against its exact base.
- `cloneparity repair-missing`: produce a verified patch for explicitly selected missing files.
- `cloneparity battle`: compare two working snapshots against one test contract.

See [advanced workflows](docs/ADVANCED.md) for the approval steps, limits and
offline validation. No model quota is required for these local CLI commands;
real-client Stop-hook behavior is not yet validated.

## Assurance research preview (2.0 beta candidate)

`assure` plans affected tests from a reviewed external dependency policy,
blocks changes to protected harness paths and distinguishes full from partial
evidence. `hunt` experimentally reduces a failing working snapshot;
`perf` compares paired command timings. See [assurance design and limitations](docs/ASSURANCE.md).
The optional authenticated proof cache can reuse a recent full pass only
under an explicitly trusted external environment contract. Default validation
always runs fresh. No AI API or runtime dependency is needed. None of these
commands is a sandbox.

Automatic dependency discovery is available as `cloneparity infer --language python`,
`dotnet`, `typescript` or `rust` (Rust requires Python 3.11+). It is read-only and advisory;
it cannot authorize skipping full validation. See [inference limits](docs/ASSURANCE.md).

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

## Coding agents and worktrees

Use CloneParity before an agent claims its tests pass, or when tests fail only in a new worktree. It can generate `.worktreeinclude` entries from confirmed findings (opt-in).

## For coding agents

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

CloneParity compares a clean checkout of HEAD with one containing your local state. Delta debugging reduces the relevant items, then further runs check the proposed cause. A confirmed set is 1-minimal, not necessarily the globally smallest set. Suggested fixes are hints, not automatically proven repairs.

[Algorithm and design details](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/DESIGN.md#how-it-works).

## Safety

By default, CloneParity works in independent temporary checkouts and withholds secret-looking files. It does not modify the source repository itself except when you explicitly opt in to an operation. Your command can still write outside the checkout, access the network, or read files available to your user account. Secret detection and redaction are heuristic; review reports before sharing.

[Safety model and exceptions](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/DESIGN.md#safety) · [Report a vulnerability](https://github.com/DamsLeMaso/CloneParity/blob/main/SECURITY.md).

## Limitations

External services and toolchains are not reproduced automatically, submodule contents are not restored, and mixed or nondeterministic failures may remain inconclusive. Use `--sibling` for supported neighboring repositories, or `--setup` to install dependencies.

[Complete limitations](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/DESIGN.md#limitations).

## Related tools

See [how CloneParity differs from worktree-copy tools, CI emulators, file-access tracers and input reducers](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/DESIGN.md#related-tools).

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
