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

### Optional project setup (unreleased)

Run `cloneparity init --dry-run`, review the command, then `cloneparity init`.
`cloneparity agents` previews the repository instructions; `cloneparity agents
--install --target both` installs them without replacing existing guidance.
`cloneparity run` uses the saved command and prints a readable verdict.
Use `--plan` for a no-execution preview. This is opt-in guidance, not a
mandatory Stop hook. Do not commit or change agent permissions automatically.

### Verify working changes without committing (unreleased)

When the user has not authorized a commit, use `cloneparity prove --plan`
then `cloneparity prove` to test the captured working changes without ignored
untracked state. Use `--against-head --repeat 2` to compare against the old
commit, and `--report` to retain the evidence. Keep this verdict separate from
fresh committed-HEAD verification. Do not infer correctness or portability
from a passing command alone.

### Optional guided gate (unreleased)

In a source checkout with the experimental workflow commands, use
`cloneparity gate --setup "<setup command>" -- <test command>` instead.
It performs verify and, when needed, diagnosis. A fresh pass with uncommitted
work returns 2: the passing HEAD must not be mistaken for tested local changes.
`cloneparity doctor` discovers possible commands without executing them.
The gate never commits or applies a fix for the agent.

## Experimental Stop-hook integration (Guardian)

See [Advanced workflows](ADVANCED.md) for a project-specific, reviewed
Stop-hook contract for Claude Code and Codex. It checks the working snapshot,
never auto-commits, and refuses changed command configuration. The user must
review and enable the hook in the actual agent. Do not claim that a hook
was installed or executed merely because the configuration was generated.

## 2. Skill

[`skills/cloneparity/SKILL.md`](https://github.com/DamsLeMaso/CloneParity/blob/main/skills/cloneparity/SKILL.md) follows the
Agent Skills format (`name` and `description` frontmatter). Copy the
`skills/cloneparity` folder to:

- Codex: `.agents/skills/cloneparity/` in a repository (tested), or the
  user skills folder of your Codex version
- Claude Code: `~/.claude/skills/cloneparity/`, or `.claude/skills/cloneparity/` in a repository
- other agents: their skills folder, if they support the format

The skill tells the agent when to use `verify` and `check`, how to read the
exit codes and how to choose a fix.

Tested with Codex CLI 0.169.0-alpha on Windows, 2026-12-13, in a project
holding the skill under `.agents/skills/cloneparity/` and asked, in plain
language, whether a fresh clone would pass:

- Codex found and loaded the skill on its own in both runs.
- First run: Codex reproduced the check by hand with `git clone` instead of
  running CloneParity. The skill now starts with "Find the command first" and
  says not to replace it with a manual clone.
- Second run: Codex looked for the `cloneparity` command, did not find it
  from its sandboxed shell (whose output was empty on that machine), and
  reported the check as unverified rather than claiming it passed.

So the skill's discovery and its "do not claim an unverified result" rule
were observed; a run in which Codex executes `cloneparity` through the skill
has not been recorded. Claude Code and OpenCode loading of the skill has not
been tested.

## 3. MCP

`cloneparity mcp` exposes `cloneparity_verify`, `cloneparity_check` and
`cloneparity_list`. Setup for Codex, Claude Code, OpenCode and Cursor:
[MCP.md](MCP.md).

## 4. Worktree tools

Claude Code, the Codex app, Conductor and similar tools copy the git-ignored
files listed in `.worktreeinclude` into each new worktree. Writing that list by
hand means guessing. `check` prints the exact patterns:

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
  files are withheld from experiments; ask the user.
- Edit `.gitignore` or commit generated output without review: the report
  proves an item is needed, not which fix is right.
- Treat `inconclusive` as a pass. It means flaky or out of budget.
