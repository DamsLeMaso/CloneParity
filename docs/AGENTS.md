# Using CloneParity with coding agents

Agents (Codex, Claude Code, OpenCode, Cursor...) run tests in the working tree
they were given. When that tree is your main checkout, a green run can rest on
files git does not have; when it is a fresh worktree, the run fails for reasons
that have nothing to do with the change. CloneParity gives the agent a cheap
gate and a precise diagnosis for both.

## 1. Tell the agent (AGENTS.md / CLAUDE.md)

Paste into the repository's `AGENTS.md` (Codex, OpenCode, Cursor and others)
or `CLAUDE.md`:

```markdown
## Fresh-clone check
Before saying a change is done, commit it and run
`cloneparity verify --setup "<setup command>" -- <test command>`.
Exit 0 means a fresh clone passes. Exit 1 means the tests depend on something
not committed: run `cloneparity check` with the same arguments and fix what it
reports (commit the file, add the setup step, or add the printed line to
`.worktreeinclude`) before finishing. Exit 3 means the tests fail anyway.
```

## 2. Skill

[`skills/cloneparity/SKILL.md`](../skills/cloneparity/SKILL.md) follows the
Agent Skills format (`name` and `description` frontmatter). Copy the
`skills/cloneparity` folder to:

- Codex: `~/.codex/skills/cloneparity/`
- Claude Code: `~/.claude/skills/cloneparity/`, or `.claude/skills/cloneparity/` in a repository
- other agents: their skills folder, if they support the format

The skill tells the agent when to use `verify` and `check`, how to read the
exit codes and how to choose a fix. Its loading by each agent has not been
tested by a model run in this release.

## 3. MCP

`cloneparity mcp` exposes `cloneparity_verify`, `cloneparity_check` and
`cloneparity_list`. Setup for Codex, Claude Code and OpenCode:
[MCP.md](MCP.md).

## 4. Worktree tools

Claude Code, the Codex app, Conductor and similar tools copy the git-ignored
files listed in `.worktreeinclude` into each new worktree. Writing that list by
hand means guessing. `check` prints the exact anchored patterns:

```sh
cloneparity check --write-worktreeinclude -- npm test
```

appends the missing ones (existing lines are kept). Only items classified as
`copy` go there. Dependencies and build output (`node_modules`, `.venv`,
`dist`, `target`) are reported as setup steps: reinstalling or rebuilding is
usually safer than copying them.

For setup scripts (a Codex environment, Conductor's `setup` script, a
`WorktreeCreate` hook...), use the `setup` lines of the fix plan, then check
the result:

```sh
cloneparity verify --setup "./scripts/worktree-setup.sh" -- npm test
```

## 5. Things an agent should not do with the report

- Copy or commit a secret because it was reported as needed. Secret-looking
  files are never copied into experiments; ask the user.
- Edit `.gitignore` or commit generated output without review: the report
  proves an item is needed, not which fix is right.
- Treat `inconclusive` as a pass. It means flaky or out of budget.
