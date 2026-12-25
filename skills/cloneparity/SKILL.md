---
name: cloneparity
description: Check that a build or test passes from a fresh clone or a new worktree, not only in this working tree, and find the exact uncommitted files or environment variables it secretly depends on. Use before claiming a change works, when tests pass locally but fail in CI or in a fresh worktree, or when setting up .worktreeinclude or a worktree setup script.
license: MIT
---

# CloneParity: does it work from a fresh clone?

A green test run in this working tree can depend on files that are not in git:
ignored config (`.env.local`, `config/local.toml`), build output (`dist/`,
`target/`), installed dependencies, untracked files, local edits, or variables
set in this shell. A fresh clone, a CI runner or a new agent worktree has none
of them. CloneParity runs the command in fresh checkouts of `HEAD` (never in
the repository itself) and finds the minimal set of local items it needs.

Requires Python 3.10+ and git. No other dependency.

## 0. Find the command first

Use the first of these that works, and use it in place of `cloneparity` below:

1. `cloneparity --version`
2. `python -m cloneparity --version` (installed as a package, or `PYTHONPATH`
   pointing to a CloneParity checkout)
3. `uvx cloneparity --version`
   (needs network once)

If none works, ask the user to install it
(`pipx install cloneparity`). Do not
replace it with a hand-made `git clone` test: that checks one clone, not
which local items are required, and misses worktree, environment and
case-sensitivity differences.

## 1. Fast gate before saying "it works"

Commit first: only committed content is in `HEAD`.

```sh
cloneparity verify -- <test command>
```

| exit | status | meaning | what to do |
|---|---|---|---|
| 0 | parity | a fresh checkout passes | done |
| 1 | broken | fails fresh, passes with local state | run `check` (step 2) |
| 3 | baseline_failed | fails with all local state | `check`: if it lists `breaking` items, your local state breaks the command (clean or restore them, after asking; `required` items, if any, are needed as well); otherwise the command itself fails: read its output |
| 2 | inconclusive | `check` only: flaky or out of budget | re-run, or raise `--timeout` / `--max-experiments` |
| 4 | error | usage, git or output error | read stderr |
| 130 | interrupted | stopped by Ctrl+C or a signal | re-run if it was not intended |

If the project needs a setup step in a fresh checkout (`npm ci`, `uv sync`,
`cargo fetch`), pass it: `--setup "npm ci"`. A missing setup step otherwise
shows up as a dependency on `node_modules`, `.venv` and similar.

If the build reads a neighbouring repository (`../shared-lib`), pass
`--sibling shared-lib`; the report suggests it when a fresh checkout fails
and the output mentions such a path.

## 2. Find the exact cause

```sh
cloneparity check --setup "<setup>" -- <test command>
```

The summary lists each required item with a fix category, then copy-pasteable
fixes:

- `copy`: a local file that must exist (config, data). Add the printed
  patterns to `.worktreeinclude` (`--write-worktreeinclude` appends them),
  or ship a template plus a setup step.
- `install` / `build`: generated content. Add the printed command to the
  setup script or CI instead of copying it.
- `commit`: a file that should be in git (untracked source, local edit,
  fixture). Review it, then `git add`.
- `mkdir`: an empty directory the code expects. Git never stores one: create
  it in the code or the setup step.
- `env`: a variable the command reads (`--env NAME` to test one,
  `--isolate-env` to test all). Document it or set it in CI.

`replaceable` means another local item would do as well (an OR dependency):
fixing only that one is enough.

`case_insensitive_ignore` means a `.gitignore` rule hides the item only
because Git matches case-insensitively here (Windows, macOS): `api/data/`
also hides `api/Data/`. Linux clones and CI behave differently. Fix the rule;
do not add an exception.

`ignored_folder` (with `ignore_rule`) means the item sits under a folder that
a rule ignores as a whole. A `!` exception cannot re-include a file there:
if the folder is source or tests, remove or narrow the rule and commit it.

Warnings matter: an absolute path of this checkout inside a required file, or
an environment variable pointing into the repository, will break in any other
location even after copying.

## 3. Rules

- Never edit the user's `.gitignore`, commit, or copy secrets on the strength
  of the report alone: it proves the item is needed, not which fix is right.
- Secret-looking files (`.env`, keys, tokens) are withheld from
  experiments (detection is heuristic); they are listed as withheld. A result that needs one stays
  `baseline_failed` unless the user allows it (`--allow-secret GLOB`).
  `suspects` lists the withheld files that the failing output names, and
  env files whose committed template lists a variable it reports missing: a lead,
  not a tested cause. Follow its recommendation; never commit the file.
- Each experiment runs the command once: a check costs several runs. Use
  `verify` for routine gates and `check` when something is broken.
- Reports: `--json FILE` (complete), `--markdown FILE`, `--html FILE`.
  The terminal summary is short on purpose.

## MCP

The same checks are available as MCP tools (`cloneparity_verify`,
`cloneparity_check`, `cloneparity_list`) with `cloneparity mcp`. They default
to a few-line summary; pass `format: "json"` for everything. Raise the
client's tool timeout: a check can take minutes.
