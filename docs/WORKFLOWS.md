# Guided diagnostics (experimental)

The workflow commands are opt-in. They do not change the behavior of
check, verify, list or MCP. Use trusted commands only: the temporary
checkouts are not an OS sandbox.

## Doctor: discover before running

    cloneparity doctor --repo .

The JSON report lists possible project commands, available tool executables,
local-only state, submodules, LFS, checkout-specific Git configuration,
environment variable names pointing into the source repository and possible
absolute paths in common manifests. It also flags conventional large output
directories and individual files over 32 MiB. No build or test is run.
These are hints, not proofs; the preflight does not measure directory sizes.

To explicitly authorize execution, use:

    cloneparity doctor --repo . --run
    cloneparity doctor --repo . --run --project node-npm

The command refuses to choose between multiple detected projects. Detection
is root-level and heuristic, with support for npm/pnpm/yarn/bun, pytest,
unittest, Cargo, .NET, Maven, Gradle, Go and Composer. Dependency setup may
need to be supplied separately; review the reported command and lockfiles.
A successful test command does not prove meaningful tests were collected.
For complex or nested repositories give your actual command after --.

## Compare existing worktrees

    cloneparity compare /path/to/first /path/to/second

Compare HEAD trees (paths whose committed entries differ) and local candidate
inventories. Shared local paths are compared by content and executable bit
when they are safe regular files of at most 8 MiB. Directories, links,
secret-looking files, deleted files and unreadable files remain unverified.
No file contents or hashes are printed. This is a difference report, not a
causal diagnosis, and external services and separate process environments
are not compared.

## Gate for coding agents

    cloneparity gate --setup "npm ci" -- npm test

The command runs the fast verify first. On a non-parity result it runs
check and returns both reports. It does not apply suggested fixes or commit.
If verify and check disagree it does not report a pass. A fresh pass does
not rule out local pollution; run check explicitly for that question.
A fresh pass returns an acceptance code of 2 if tracked changes or non-ignored untracked paths remain: HEAD passed, but the uncommitted work was not validated. Review these paths before claiming completion. The gate also rejects changes to HEAD or status during verification. Do not commit without the user's authorization.

For agent integrations, add the gate to your AGENTS.md or CLAUDE.md acceptance instructions. It is not automatically installed as a hook.

## Verify a proposed setup fix

    cloneparity verify-fix --proposed-setup "npm ci" -- npm test

Use the proposed setup as a complete replacement for the original setup
(if any). The command runs two independent clean-HEAD attempts before and
two after the change, with no persistent result cache, and reports verified
only if both before attempts fail normally in the command phase, both after
attempts pass, and the commit stays the same. This verifies a setup change,
not an arbitrary patch or a globally reproducible environment.
No source file or Git configuration is modified by CloneParity itself.

## Limitations and next steps

Launch the optional read-only local interface with `cloneparity gui`. It requires Tkinter and a graphical display, and provides doctor and worktree comparison reports without executing project commands.

The new execution workflows are CLI-first. No additional MCP tools, automatic agent hook, automatic patch application, or native submodule restoration are provided here. Submodule checkout status and large candidates are surfaced as hints.
The gate can save diagnostic experiments on passing projects; it does not
make copying individual directories faster. Do not compare secrets or
automatically exclude large directories that may be needed.
