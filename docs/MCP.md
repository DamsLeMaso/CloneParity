# MCP server

`cloneparity mcp` runs a [Model Context Protocol](https://modelcontextprotocol.io)
server on stdio, so a coding agent can check that a repository works from a
fresh clone before it opens a pull request, and learn which local files it
forgot to commit.

The server has no dependency beyond CloneParity itself. It speaks JSON-RPC 2.0
over newline-delimited stdio and accepts protocol versions `2025-06-18`,
`2025-03-26` and `2024-11-05`.

## Setup

Install CloneParity first (`pip install git+https://github.com/DamsLeMaso/CloneParity`)
so that `cloneparity` is on your `PATH`.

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

### `cloneparity_check`

Runs the full analysis (see the [README](../README.md#how-it-works)) and
returns a Markdown report followed by the JSON result.

| Argument | Type | Required | Meaning |
|---|---|---|---|
| `repo` | string | yes | Absolute path of the repository. |
| `command` | string | yes | Shell command to check, e.g. `python -m pytest -q`. |
| `setup` | string | | Shell command run first in each checkout, e.g. `npm ci`. |
| `timeout` | number | | Seconds per run (default 600). |
| `max_experiments` | integer | | Experiment budget (default 60, lower than the CLI's 200). |
| `layout` | `clone` or `worktree` | | Checkout type. |
| `exclude`, `env`, `isolate_env` | | | As above. |

A failing analysis is a normal result (`status: broken`), not a tool error.
Usage errors (missing `repo`, not a Git repository) are returned with
`isError: true` so the agent can correct its call.

## What the agent should know

- The tool never modifies the repository; it works in temporary checkouts.
  It does run the given command, as the user, with network access: the
  [isolation limits](../README.md#safety) apply.
- An analysis can take several minutes. Raise the client's tool timeout if
  needed (`tool_timeout_sec` in Codex, the `MCP_TOOL_TIMEOUT` environment
  variable in Claude Code).
- Suggested fixes are hints. Causes are verified experimentally (the
  `confirmed` field), but the reason *why* a file is needed is not.

## Manual test

```bash
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"t","version":"0"}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | cloneparity mcp
```
