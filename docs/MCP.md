# MCP server

`cloneparity mcp` runs a [Model Context Protocol](https://modelcontextprotocol.io)
server on stdio, so a coding agent can check that a repository works from a
fresh clone before it opens a pull request, and learn which local files it
forgot to commit.

The server has no dependency beyond CloneParity itself. It speaks JSON-RPC 2.0
over newline-delimited UTF-8 stdio (its own output is ASCII-only, safe on any
console code page) and accepts protocol versions `2025-11-25`, `2025-06-18`,
`2025-03-26` and `2024-11-05`.

Tool calls run in worker threads: `ping` is answered during an analysis,
`notifications/cancelled` stops the command's whole process tree and removes
the temporary checkouts, and closing stdin does the same for every running
call. When the call carries a `progressToken`, each experiment is reported
with `notifications/progress`.

## Setup

**As a plugin (Claude Code, Codex).** The repository is also a plugin
marketplace. The plugin bundles this server (started with `uvx cloneparity
mcp`, so [uv](https://docs.astral.sh/uv/) must be installed) and the
[Agent Skill](https://github.com/DamsLeMaso/CloneParity/blob/main/skills/cloneparity/SKILL.md):

```bash
claude plugin marketplace add DamsLeMaso/CloneParity
claude plugin install cloneparity@cloneparity-tools

codex plugin marketplace add DamsLeMaso/CloneParity
codex plugin add cloneparity@cloneparity-tools
```

Codex stops a tool call after its default timeout; for long test suites,
configure the server in `config.toml` as shown below with `tool_timeout_sec`.

**By hand.** Install CloneParity (`pipx install cloneparity`)
so that `cloneparity` is on your `PATH`, or let [uv](https://docs.astral.sh/uv/)
fetch it: replace the command `cloneparity mcp` below with
`uvx cloneparity mcp`.
For example, with Claude Code:

```bash
claude mcp add cloneparity -- uvx cloneparity mcp
```

The first start downloads it (a few seconds); uv caches it after that.

**Codex**

```bash
codex mcp add cloneparity -- cloneparity mcp
```

or in `~/.codex/config.toml`:

```toml
[mcp_servers.cloneparity]
command = "cloneparity"
args = ["mcp"]
tool_timeout_sec = 900   # an analysis runs your test command many times
```

**Claude Code**

```bash
claude mcp add cloneparity -- cloneparity mcp
```

or, shared with a project, in `.mcp.json` at the repository root:

```json
{
  "mcpServers": {
    "cloneparity": { "command": "cloneparity", "args": ["mcp"] }
  }
}
```

**OpenCode**, in `opencode.json`:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "cloneparity": { "type": "local", "command": ["cloneparity", "mcp"], "enabled": true }
  }
}
```

**Cursor**, in `.cursor/mcp.json` at the repository root (or
`~/.cursor/mcp.json` for every project):

```json
{
  "mcpServers": {
    "cloneparity": { "type": "stdio", "command": "cloneparity", "args": ["mcp"] }
  }
}
```

This follows the MCP page that cursor.com/docs/mcp redirects to (read on
2026-12-14); it was not run in Cursor. That page names no tool timeout
setting, so a long analysis may hit the client's default.

**Other clients**: any client that starts stdio servers. Use
`python -m cloneparity mcp` as the command if the script is not on `PATH`.

## Tools

### `cloneparity_list`

Lists what a fresh clone would not have: ignored, untracked, modified and
deleted paths, plus withheld secret-looking files. Runs nothing; marked
read-only.

| Argument | Type | Required | Meaning |
|---|---|---|---|
| `repo` | string | yes | Absolute path of the repository. |
| `exclude` | string[] | | Glob patterns to ignore. |
| `env` | string[] | | Environment variable names to list as candidates. |
| `isolate_env` | boolean | | List every non-essential environment variable as a candidate. |

### `cloneparity_verify`

The fast gate to call before claiming a change works: one run in a fresh
checkout of `HEAD`; on failure, one more with all local state, to tell
`broken` (depends on something not committed) from `baseline_failed` (fails
anyway). Same arguments as `cloneparity_check` except `max_experiments`.
For a `baseline_failed`, `cloneparity_check` goes further: its `causes` with
`"effect": "breaks"` are the local items that break the command (fix `clean`,
`restore` or `unset`). When a fresh checkout fails too, it may also list the
items the command needs (no `effect`), next to the ones that break it.
Uncommitted changes are not in `HEAD`: commit first.

### `cloneparity_check`

Runs the full analysis (see the [README](https://github.com/DamsLeMaso/CloneParity/blob/main/README.md#how-it-works)): the
minimal set of local items the command needs, verified, with fixes
(`.worktreeinclude` patterns, setup commands, files to commit, variables).

| Argument | Type | Required | Meaning |
|---|---|---|---|
| `repo` | string | yes | Absolute path of the repository. |
| `command` | string | yes | Shell command to check, e.g. `python -m pytest -q`. |
| `setup` | string | | Shell command run first in each checkout, e.g. `npm ci`. |
| `timeout` | number | | Seconds per run (default 600). |
| `max_experiments` | integer | | Experiment budget (default 60, lower than the CLI's 200). |
| `layout` | `clone` or `worktree` | | Checkout type. |
| `format` | `summary`, `markdown` or `json` | | Size of the text result (default `summary`, a few lines). |
| `siblings` | string[] | | Sibling repositories, `NAME` or `NAME=PATH`, made available at `../NAME` in each checkout (CLI `--sibling`). |
| `exclude`, `env`, `isolate_env` | | | As above. |

`structuredContent` always carries the verdict, causes with their fix
category, the fix plan and warnings. `experiments` is the number of
experiments with `format: "summary"` or `"markdown"`, and the list of
experiments with `format: "json"`. The result is not size-limited: with
`format: "json"` and a long analysis it can be large.

A failing analysis is a normal result (`status: broken`), not a tool error.
Usage errors (missing `repo`, an argument of the wrong type, not a Git
repository) are returned with `isError: true` so the agent can correct its
call. Both run tools are annotated as running arbitrary commands
(`destructiveHint: true`): CloneParity does not modify the repository, but the
command itself runs with the user's rights and can.

### Code-understanding tools (experimental)

Five additional read-only tools expose the local code-understanding engine
described in [CODE-UNDERSTANDING.md](CODE-UNDERSTANDING.md). They never import
or execute the analysed code, refuse symlinks and binary files, and clamp all
budgets and result counts. Results are advisory navigation, not proof.

| Tool | Arguments (all optional except `repo`) | Meaning |
|---|---|---|
| `cloneparity_map` | `repo`, `budget`, `max_files`, `max_symbols`, `include`, `exclude` | Bounded repository map: languages, files and top-level symbols. |
| `cloneparity_search` | `repo`, `query`, `limit`, `budget`, `detail`, `fusion`, `include`, `exclude` | Hybrid BM25F + symbol/path/graph ranking; supports `lang:`, `kind:`, `path:` filters in `query`. |
| `cloneparity_symbol` | `repo`, `name`, `budget`, `detail`, `include_dependencies`, `include`, `exclude` | Find a symbol definition by name or qualified name and return bounded detail. |
| `cloneparity_ast` | `repo`, `pattern`, `language`, `limit`, `include`, `exclude` | Structural AST search (Python, `$name`/`$*name`) or token-pattern search for other languages. |
| `cloneparity_context` | `repo`, `query`, `focus`, `budget`, `detail`, `fusion`, `language`, `include_dependencies`, `include_architecture`, `include_recent`, `recent_commits`, `full_code`, `dedupe`, `include`, `exclude` | Progressive context for a task, with budget, optional focus, dependency hints, architecture/cycle summary, recent Git changes, session continuity and optional full-file code. |

All return text content and `structuredContent` with `metrics` (budget, tokens
used, naive baseline, saved percentage). Detail levels are `summary`,
`signature`, `snippet` and `code`; `fusion` is `rrf` (default) or `weighted`.
The server keeps a per-session, per-repository deduplication/continuity ledger:
a code block already sent in the session for that repository is replaced by a
short marker, and context responses can include recent session files/queries. Tokens are estimated as
`ceil(chars / 4)`.

## What the agent should know

- The tool does not modify the repository; it works in temporary checkouts.
  It does run the given command, as the user, with network access: the
  [isolation limits](https://github.com/DamsLeMaso/CloneParity/blob/main/README.md#safety) apply.
- An analysis can take several minutes. Raise the client's tool timeout if
  needed (`tool_timeout_sec` in Codex, the `MCP_TOOL_TIMEOUT` environment
  variable in Claude Code).
- Suggested fixes are hints. Causes are verified experimentally (the
  `confirmed` field), but the reason *why* a file is needed is not.

## Manual test

```bash
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"t","version":"0"}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | cloneparity mcp
```

## Tested clients

| Client | Version | Result |
|---|---|---|
| Codex CLI (`codex exec`) | 0.169.0-alpha | 2026-12-13, current server: asked in plain language, the model called `cloneparity_verify` (`broken`) then `cloneparity_check` (`broken`, confirmed, `config.local.json`, fix `copy`) and quoted the suggested `.worktreeinclude` line `/config.local.json`; 29,649 tokens for the whole session |
| OpenCode | 2.4.1 | server connected and tools listed (`opencode mcp list`); a model-driven run was attempted on 2026-12-13 and stopped at the provider, whose API key had expired |
| Claude Code | 2.1.325 | 2026-12-14: server connected (`claude mcp list`, isolated config) and plugin manifest valid (`claude plugin validate .`); no model-driven run (a `claude -p` run on 2026-12-13 stopped at login before any tool call) |
| Cursor | - | not tested; config from Cursor's documentation |

## Research-preview assurance planner

`cloneparity_assurance_plan` accepts a local `repo` and independently
reviewed external `policy` path. It returns impact and protected-path
findings plus exact snapshot/policy hashes, never runs tests and never
claims acceptance. See [Assurance](ASSURANCE.md). Execution commands remain
CLI-only until bounded cancellation is integrated and validated in MCP.

## Working-snapshot proof MCP (unreleased)

`cloneparity_prove` takes `repo` and an explicit `argv` array. The default
is a plan; review its contract_sha256, command, setup and snapshot before
execution. Send the same arguments with execute=true and expect_contract
set to that hash. Different commands, options or snapshots are refused.
The response contains compact evidence and timings, without output tails.
Cancellation propagates to the existing process-tree runner during tests;
Git preparation and snapshot scanning remain cooperative boundaries, not
hard-cancelled subprocesses. No operating-system isolation is claimed.

## Observed test impact

`cloneparity_coverage_plan` accepts a local repository, exact candidate
commit, reviewed external policy and its hash, external coverage report
and pinned baseline inventory. The structured response contains at most
128 priority test IDs by default (maximum 512), counts and uncertainty
reasons; it deliberately does not duplicate that list in prose. No command
runs and no acceptance is established. See [coverage impact](COVERAGE-IMPACT.md).
Cancellation is cooperative before and after the bounded planning call.
