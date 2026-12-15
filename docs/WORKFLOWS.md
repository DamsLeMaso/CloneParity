# Guided diagnostics (experimental)

The workflow commands are opt-in. They do not change the behavior of
check, verify, list or MCP. Use trusted commands only: the temporary
checkouts are not an OS sandbox.

## Configure once, run repeatedly

    cloneparity doctor --summary
    cloneparity init --dry-run
    cloneparity init
    cloneparity run --plan
    cloneparity run

For a project with an unusual build or test command:

    cloneparity init --setup "npm ci" -- npm test

init saves a root-level cloneparity.json with schema 1, command (a direct
argument array or a trusted shell string) and optional setup (shell string).
It does not execute anything, does not overwrite existing configuration, and
refuses linked configuration files. Review it before committing. Do not store
credentials in commands; the secret check is heuristic, not exhaustive.

run uses this configuration if neither an explicit command nor --project
is given. Explicit arguments take precedence; --setup overrides the saved
setup. If no config exists, a single detected project can be selected.
--plan executes nothing. run produces a short verdict by default;
run --json returns the structured report (without command output tails).
Use run --report PATH to save JSON and keep the concise terminal verdict in
one execution; PATH must be a new file outside the repository.
Existing gate and doctor JSON
defaults are unchanged. Only run trusted commands in trusted repositories.

    cloneparity agents
    cloneparity agents --install --target both

The first command previews repository-level instructions. The second explicitly
installs an idempotent marked block in AGENTS.md and CLAUDE.md. Existing text
is retained, linked files refused, and no global agent settings are changed.
Use --target codex or --target claude for only one file. These instructions
encourage a completion check but do not enforce it as a runtime hook.
Commit configuration and guidance only when authorized; a dirty tree remains
an unverified acceptance result even if the old HEAD passes.

## Prove current changes before committing (experimental)

    cloneparity prove --plan
    cloneparity prove
    cloneparity prove --against-head --repeat 2
    cloneparity prove --report /path/outside/repo/proof.json

This addresses a common coding-agent gap: an old HEAD may pass even when
the uncommitted fix is broken. prove tests a private checkout of HEAD with
the working bytes of changed tracked files and non-ignored untracked files,
including deletions. It does not commit, stage, stash or push source changes.
Ignored untracked state is not copied. The source index and changed bytes
are checked before and after each run; a changed source invalidates the
verdict. The SHA-256 identifies the captured HEAD and change manifest, not
an OS environment or a signed security attestation.

--against-head separately runs the same command on unchanged HEAD.
It reports observed improvement/regression or matching outcomes, not a
guarantee that a particular edit caused the difference. --repeat 1..3 uses
independent checkouts by default and reports mixed outcomes as inconclusive.

For small, read-only tests where fingerprinting is inexpensive, an
optional experiment is:

    cloneparity prove --against-head --repeat 2 --reuse-checkout

This optional mode reuses a checkout only within the same snapshot group
and only if a bounded fingerprint of its entire regular tree (including
private Git metadata and ignored files) is unchanged. Links, reparse
points, hardlinks, unstable reads, more than 100000 entries or more than
2 GiB of files disable reuse. Scanning is limited to approximately two
seconds per fingerprint and four seconds in total per proof (checked
between filesystem operations; a blocking I/O call may overrun the budget).
On budget exhaustion, fresh checkouts are used instead.
Changed or inconclusive checkouts are
discarded; candidate and HEAD never reuse one another's checkout.
This is not a reset of arbitrary command side effects, nor a sandbox.
Repeated runs in this mode may not be independent fresh clones; omit
the flag for final independent acceptance. The report records created,
reused and rejected checkouts, reuse-check time, and final cleanup status.
By default, independent fresh checkouts copy the private Git object
store and shallow boundary instead of invoking Git's pack transport.
`--copy-objects` explicitly selects the same strategy;
`--transport-checkout` forces the historical transport for comparisons
or compatibility testing.
Tags, including annotated tags, are carried over for version discovery.
Each checkout has its own files and objects, with no alternates or hardlinks
to the seed. Unsupported layouts or failed copies fall back to the original
transport after removing the partial checkout. JSON records the creation
method and reuse rejection reasons. This does not imply a speed
guarantee across repositories. On one Windows Syphal pilot, copy-only was
faster than transport (42.74 vs 78.92 seconds, four independent checkouts,
one sequential run per mode). A subsequent revision measured 45.42 seconds
for copy-only and 46.24 seconds for bounded reuse; both reuse attempts
exceeded their time budget and fell back to fresh copies. Keep reuse off
unless measurements on your own workload justify it.

No persistent cache is created: at most one experiment checkout plus the
private seed are retained during a run, and both are removed on normal
completion or handled failure. An abrupt process or OS termination may
leave temporary directories; no automatic deletion of other runs occurs.
Exit 0 means the captured candidate passed; 1 means it failed; 2 means
inconclusive or the source changed; 4 is an unsupported or invalid request.
An inconclusive baseline also makes a requested comparison inconclusive.
A failed setup is inconclusive rather than a failed test: the requested
command never ran. The JSON report includes cumulative wall-clock
`timing_seconds` for initial capture, seed creation, checkout, overlay,
execution (including setup), source revalidation, cleanup and total.
These are measurements, not performance guarantees; the total also includes
unclassified orchestration overhead.

--plan reads the change manifest but executes no project command.
Use --plan --expect-snapshot SHA256 to check whether an old report still
identifies the current working changes without running the build again.
Without --plan, --expect-snapshot refuses to execute if the snapshot changed.
A matching fingerprint does not establish that the environment is unchanged.
--json emits the full evidence; --report saves it in one execution.
The report includes redacted command output, so review before sharing.
The maximum changed-file budget defaults to 512 MiB and 10000 paths.
Increase --max-mib explicitly if appropriate. It never silently drops
large or secret-looking changed files. Links, directory transitions, sparse
or assume-unchanged indexes, merge conflicts, submodules and Git LFS are
not supported by this initial workflow.

This is not a clean committed-HEAD check: Git filters, mode handling and
future staging can alter a commit. Use run or verify again after an
authorized commit. Inherited environment and external state are not fully
isolated; --isolate-env narrows environment inheritance but is not a sandbox.
Commands must be trusted, and passing tests do not guarantee correctness.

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
