# A new git worktree is missing .env and local config

`git worktree add` checks out the committed files only. Everything git ignores
stays behind: `.env`, `config/*.local.json`, generated code, `node_modules`.
Coding agents that work in worktrees (Claude Code, the Codex app, Conductor)
hit this on every new task: the tests fail in the worktree, and it is not
clear whether the agent's change broke them or the worktree lacks a file.

## See the problem

With the [demo project from the first guide](tests-pass-locally-fail-in-ci.md#reproduce-it):

```bash
git worktree add ../demo-feature -b feature
cd ../demo-feature && python -m unittest discover -s tests
# FileNotFoundError: ... 'config/settings.local.json'
```

## Copy the right files, not all of them

Claude Code, the Codex app and Conductor copy the ignored files listed in a
`.worktreeinclude` file (gitignore syntax) into each new worktree. Listing
every ignored file is slow and copies secrets and stale build output; guessing
misses files. CloneParity finds the files the command actually needs and
appends them:

```bash
cd ../demo
cloneparity check --write-worktreeinclude -- python -m unittest discover -s tests
cat .worktreeinclude
# added by cloneparity
config/settings.local.json
```

Only items classified as `copy` are written, and only after the result is
confirmed. Secret-looking files such as `.env` are never copied by CloneParity;
if your tests need one, add it to `.worktreeinclude` yourself, knowingly.
Dependencies and build output (`node_modules`, `.venv`, `target`) are reported
as setup steps instead: reinstalling is usually safer than copying.

Commit `.worktreeinclude` so every clone and every agent gets the same list.

## Check a setup script

If your tool runs a setup script in new worktrees (a Codex environment,
Conductor's `setup`, a Claude Code `WorktreeCreate` hook), check that a fresh
checkout plus that script is enough:

```bash
cloneparity verify --setup "./scripts/worktree-setup.sh" -- npm test
```

## Let the agent check for itself

With the [MCP server](../MCP.md) (`uvx cloneparity mcp`) or the
[Agent Skill](https://github.com/DamsLeMaso/CloneParity/blob/main/skills/cloneparity/SKILL.md),
an agent can run the same check before it reports that the tests pass, and
tell a missing file from a real failure. See
[Using CloneParity with coding agents](../AGENTS.md).
