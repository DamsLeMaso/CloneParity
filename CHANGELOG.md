# Changelog

## Unreleased

- Added an experimental read-only code-understanding engine (zero dependencies): multi-language token/symbol/import extraction, safe file discovery, parse/index caches with reuse of unchanged parsed files, import and call graph, iterative cycle detection, architecture summary, recent Git metadata, Python AST and token-pattern search, hybrid BM25F + symbol/path/graph ranking with weighted/RRF fusion (RRF default), repository map, symbol lookup, progressive budgeted context with session continuity and `full_code`, session deduplication and five CLI commands (`map`, `search`, `symbol`, `ast`, `context`) plus five MCP tools (`cloneparity_map`, `cloneparity_search`, `cloneparity_symbol`, `cloneparity_ast`, `cloneparity_context`). Includes a reproducible local A/B/C benchmark (500–2000 files), an independent pinned real-project benchmark (10 repositories, 94 tasks, 11 variants, AST oracle) and a 5k/10k/50k scale benchmark. Audit hardening covers nested scopes across languages, Python syntax-error fallback, incremental rename/delete coherence, multi-project/session isolation and cache invalidation.
- Development: `python tests/parallel.py` runs the test suite in several processes.
- Hardened Git inspection, proof capture, workspace snapshots, secret scanning, reports, attestations, policy/config reads and cache files: strict output validation, bounded reads, identity checks and no following swapped links; cleanup and checkout reuse reject special files, hard links and unsafe roots.
- Fixed `minimize`/`ddmin` returning a singleton when the predicate already passes on the empty set, and fixed cancellation replies and error paths in MCP and workflow reads.

## 2.2.0 - 2026-12-25

Found by running `cloneparity check` on well-known open source projects (express, chalk, commander.js, click, itsdangerous, itoa).

- Python projects with a `uv.lock` run `uv run python -m pytest -q` by default. The first `python` on `PATH` was used, which often has no pytest, and the result was a misleading `baseline_failed`.
- `python -m pytest` with a Python that has no pytest is reported as such, with what to do, after two runs. Up to 14 more were made before.
- A lock file that `.gitignore` leaves out is no longer used: `cargo test --locked` blamed the missing `Cargo.lock` of libraries, and `npm ci` was suggested where it cannot work. `npm install` is suggested instead.
- Faster with large dependency folders (express: 90 s instead of 184 s, with both versions running side by side on a busy machine): files are copied in parallel, a kept folder is compared only when it is used again, and `node_modules` or `.venv` is no longer tried empty or searched for absolute paths.
- Files of installed packages with a secret-looking name (`certifi/cacert.pem`, `secrets.pyi`) are copied unless their content looks secret. Leaving them out could break the package.
- Windows: accented letters printed by `cmd.exe` and other non-UTF-8 programs are readable.
- The error shown leaves out npm configuration warnings and the counters of `node --test`.

## 2.1.0 - 2026-12-25

- `cloneparity check` and `verify` work without a command: they run the one saved by `cloneparity init`, or the project's usual test command when there is only one, and say which. It was an error before. `check --` with nothing after it still is.
- With Node.js, the error shown is the message and the line of your code, without the internals of Node.js. Paths are relative to the clone. Reports keep the last 40 lines of each run instead of 20, so that a long stack no longer hides the message.
- `--help` lists only the four main commands; `--help-all` lists the others.

## 2.0.0 - 2026-12-25

Options, exit codes, JSON fields and MCP parameters of 1.2.0 are kept.

### Changed behaviour

- The command runs in the folder you are in: `cloneparity -- npm test` works from a package of a monorepo. It ran at the root of the checkout before; `--cwd .` keeps that, and `--repo` and the MCP server still use the root. So does the GitHub Action, unless its `args` give `--cwd`.
- Windows: a program given by a relative path (such as `.venv\Scripts\python`) is taken from the checkout, no longer from the original repository, which could report parity for a clone that lacks it. A bare name such as `python` is the first one on `PATH`, as in a shell, no longer the Python that runs CloneParity.

### Better `check` and `verify`

- In a terminal, `check` and `verify` show one progress line and a result in plain language: what is missing, the proof, the error and how to fix it. Pipes, CI logs, agents and reports are unchanged. `CLONEPARITY_SCREEN=0` or `1` overrides the choice.
- Large folders such as `node_modules` are no longer copied again for each run. They are kept between runs, compared entry by entry and repaired from the original when the command changed them. `--fresh-checkouts` turns this off.
- Suggested install and build steps name the real command when the lock file or `package.json` tells it (`pnpm install --frozen-lockfile`, `npm run build`), once per folder.
- `parity` says that environment variables were not tested without `--isolate-env`.
- Windows: `cloneparity check -- npm test` works. `npm`, `npx`, `yarn`, `pnpm` and other `.cmd` or `.bat` programs could not be started unless the command was one quoted string, and the result was a misleading `baseline_failed`.
- A command that could not be started is reported as such, with the reason, without further runs.
- `check --fix` stages the confirmed files that belong in the repository and lists local ones in `.worktreeinclude`, then prints how to undo it and what is left. It never commits, deletes or stages secret-looking files.
- `cloneparity -- COMMAND` is short for `check`; `cloneparity` alone suggests the project's test command; an unknown command says what to type; `--help` lists the main commands first.
- `node_modules`, `.venv` and similar installed folders are reported whole instead of package by package, which saves many command runs.
- `check` needs fewer command runs when several items are required and the error names none of them: on a sample with 40 candidates and three required files, the whole check takes 30 runs instead of 75.
- A missing variable that the committed `.env.example` (or `.sample`, `.template`, `.dist`) lists now points to the withheld `.env` as a suspect. The `.env` itself is not read.
- `check` first tries the local items that the failing output names, one error after the other, before the blind search. On a sample with 40 candidates, three files named in turn take 17 command runs instead of 75, and one takes 7 instead of 14. Causes are tested and confirmed as before; a misleading name costs up to a few extra runs.
- When every checkout fails and the output names a withheld secret-looking file such as `.env`, `check` and `verify` now report it as a suspect with a fix, in all reports and MCP results. It is still never copied or tested, and the status and exit code are unchanged. Other withheld files are listed by name.

### Experimental commands

They may change in any release; `check` and `verify` do not need them.

- Extended advisory Python harness review with new tautologies, identical operands, swallowed exceptions, broad exception checks, mock overrides and unreachable direct checks; exact committed-blob audit on protected gate refusals.
- Opt-in resource-aware worker planning for affected batches, bounded by explicit memory/disk estimates and available capacity; no hard resource enforcement.
- Opt-in bounded affected-command batches with one private seed, independent fresh checkouts, and wave-level source/policy revalidation. Never full acceptance.
- Experimental coverage-plan: pinned baseline pytest contexts, bounded test prioritization for early feedback, and a reproducible controlled NetworkX benchmark. Full acceptance remains mandatory.
- Opt-in authenticated local full-test receipt cache with explicit reuse, expiry and environment/policy/snapshot invalidation. Cached results are distinct from fresh passes; trust in external inputs and key is required.
- Incremental Python syntax-fact reuse on graph misses, with fresh resolution, bounded storage and randomized differential tests.
- Advisory protected Python harness AST comparison: removed tests/checks, skip markers and trivial assertions. Never overrides protected-path refusal.
- Performance Guard collects platform-specific command CPU and memory counters, with an explicit optional resource gate. POSIX max RSS and Windows job peak committed bytes are not interchangeable.
- MCP working-snapshot proof: reviewed command/snapshot contract, explicit execution, compact receipts and cooperative cancellation. Cleanup failure now invalidates an otherwise passing proof verdict.
- Opt-in single-slot, content-addressed advisory dependency graph cache; exact parser and runtime identity, bounded size, atomic replacement and corruption fallback. No test verdict is reused.
- Advisory TypeScript package/project-reference and Rust Cargo manifest graphs, including local and inherited path dependencies. No project execution; Rust inference requires Python 3.11+.
- Advisory, bounded static Python import and literal .NET ProjectReference inference via CLI and read-only MCP. Reports affected paths/projects and uncertainty without running project code or claiming test coverage.
- Research preview: external pinned impact policy, protected-path gate, unsigned evidence matching, bounded regression reduction and paired command performance comparison. No persistent cache can bypass acceptance.
- Experimental Guardian Stop-hook preview and explicit new-file installation for Claude Code and Codex. The local adapter is testable without model calls; actual client integration is not yet validated.
- Experimental `verify-patch`, `repair-missing` and `battle` workflows for scoped test evidence, without applying changes to the source.
- Independent object-copy checkouts by default with transport fallback; bounded optional reuse checks and phase timing reports. Measured on a private Windows pilot; speedups vary by workload.
- Experimental `prove` command tests an uncommitted working snapshot without committing or copying ignored untracked state; optional independent HEAD comparison, repeated runs, and SHA-256 evidence report. Rejects unsupported or unsafe snapshots rather than silently dropping changes.
- Configure a reviewed test command once with `init`, preview it with `run --plan`, and get a concise acceptance verdict with `run` (or JSON with `--json`).
- Preview or explicitly install idempotent project-local agent guidance; no global configuration or mandatory hooks changed.
- Optional human-readable doctor and comparison summaries.
- Experimental guided CLI workflows: read-only `doctor`, project detection, `compare` for two worktree inventories, `gate` for verify-then-diagnose, and `verify-fix` for repeated clean-checkout setup verification.
- Portability preflight reports submodules, checkout-specific configuration, tool availability and potentially expensive local candidates without executing project commands.
- Optional Tkinter GUI for read-only inspection and worktree comparison; no new runtime package dependencies.

## 1.2.0 - 2026-12-14

- `--sibling NAME[=PATH]` (MCP: `siblings`): each checkout gets a clean clone
  of a neighbouring repository's `HEAD` at `../NAME`, reset before every
  experiment (including what `git status` does not show: empty directories,
  git config and refs), for builds that read `../shared-lib`. When a fresh checkout
  fails and the output mentions `../NAME` for an existing neighbour, the
  report suggests the option.
- The repository is a Claude Code and Codex plugin marketplace
  (`.claude-plugin/`): the plugin bundles the MCP server and the Agent Skill.
- Documentation site with two walkthroughs, served from `docs/` by GitHub
  Pages.

### Fixed

- Under `uvx` (and other launchers that put a tool's environment first on
  PATH without activating it), the checked command ran CloneParity's own
  `python` instead of the user's, so `python -m pytest` failed for lack of
  pytest. When uv launched CloneParity, that first PATH entry is now
  removed; an activated virtualenv, or one put on PATH by hand (a Docker
  image's `ENV PATH=/opt/venv/bin:$PATH`), is left alone.
- Restoring local state could take most of a run without a word: on one
  project, about 26 GB of ignored data and report folders were copied for a
  single experiment. When copying into one checkout takes over 60 s, the
  report now names the slowest items and suggests `--exclude`.
- In reverse search, a folder whose files each break the command (a stale
  build output that a tree-walking check reads) was narrowed down to one
  file, and deleting that file would not have fixed it. The folder is now
  kept whole when its other entries also make the command fail.
- Checkouts were never reused when the repository is shallow: git then
  copies its objects as read-only packs, and any read-only file blocked the
  in-place reset. Read-only files under `.git` no longer count; on a
  6,200-file shallow clone, a run went from 628 s to 168 s.
- An ignored file under an ignored folder (`tests` in `worker/.gitignore`)
  was advised as a copy into `.worktreeinclude`, which leaves CI without it,
  and a `!` exception cannot re-include it. The report now gives the
  folder and its rule (`ignored_folder`, `ignore_rule`) and suggests
  removing the rule and committing the folder; files under a `tests` or
  `spec` folder count as code to commit, unless they look like local state
  (a dotted path such as `.auth/`, a config extension, `local` in the name).
- `OLDPWD` is no longer reported as a variable pointing into the
  repository: it is the shell's previous directory, not a setting.
- Secret detection missed common names such as `DB_PASSWORD` and
  `AWS_SECRET_ACCESS_KEY` in file contents and output, redacted only the
  first line of a private key, and did not treat `*_KEY` or `*_DSN`
  variables as secret. All three are covered now.
- Suggested commands quoted unusual file names with double quotes, where
  `$(...)` still runs in bash and PowerShell; such names now get single
  quotes. A name containing a line break is no longer written to
  `.worktreeinclude`.
- A file named `-n` got the advice `git add -n`, a dry run; every suggested
  command now puts `--` before the path. Names starting with `-` or `@` are
  quoted, since PowerShell splits `-a.txt` and reads `@a` as splatting.
- CLI progress on stderr printed the repository's absolute path; the home
  directory is now shown as `~` there too, as in MCP progress.
- MCP server: a deeply nested JSON message stopped it, and `SIGTERM` did not
  stop running analyses (the handler was installed after the server
  started). Error and progress messages now hide secrets and the home
  directory like reports do. A non-string tool name gets an invalid-params
  error.
- `--timeout` (and the MCP `timeout` argument) rejects zero, negative and
  non-finite values instead of starting an analysis that cannot work.
- The home directory was replaced inside longer names (`/home/a` in
  `/home/ab`), and not at all on Windows when its case differed.
- When local state breaks the command, a second, independent breaker went
  unnoticed: the report said every item was found and the suggested cleanup
  left the command failing. One more run, without the listed items, now
  checks it, and the report says when the cleanup is not enough.
- On Windows, `--env MyToken` had no effect when the variable is set as
  `MYTOKEN`: the variable stayed in every run and the result was a false
  `parity`. Names now match whatever case the environment uses.
- An alternative source inside the same folder (`data/b.json` for
  `data/a.json`) was never tried, so an OR dependency there was reported as
  a single required file.

## 1.1.0 - 2026-12-13

- Reverse search: when the command fails with all local state but a fresh
  checkout passes, `check` isolates and verifies a 1-minimal set of local
  items that break it (leftover or stale files, local edits, variables).
  They are reported as causes with `"effect": "breaks"` and a cleanup hint
  (`git clean`, `git restore`, `unset`); the status stays `baseline_failed`
  (exit code 3). The kind of failure reported in
  google/elephant-goldfish-model#683 and tekmora/praetor#1234, where nested
  Claude Code worktrees under `.claude/worktrees/` break a test or a scan
  that passes in a clean checkout.
- When the command needs some local items and fails on others (a fresh
  checkout and the full tree both fail), `check` looks for a passing
  configuration by leaving out parts of the local state, then isolates and
  verifies both sets. Reports list them in separate sections.
- Nested Git worktrees and repositories (for example `.claude/worktrees/x`)
  are kept as one unit: the analysis no longer narrows them down to a file
  inside them, and the hint is `git worktree remove` or skipping the folder,
  never deleting files in it.
- Fixed: the `.git` file of a nested worktree was copied into checkouts, so a
  `git` command run in that folder could change the original repository. It
  is now reported as a link pointing outside the repository and not copied.
- Fixed: on Windows with Python 3.10, Ctrl+C or Ctrl+Break could take
  effect only when the running command ended. `Popen.wait(timeout)` waited
  again with a negative time left after an interruption, which Windows read
  as a wait of about 49 days; the command is now polled.
- A `baseline_failed` now costs one more run (the fresh checkout), also when
  the command fails everywhere.
- `PATH` and mixed-installation warnings are shown only when no local cause
  explains a `baseline_failed`.
- `list --json` prints the candidates, withheld, excluded and skipped paths
  as JSON.
- A repository without commits gets a clear error: a fresh clone would be
  empty.
- On Windows, a stray file named after a device (`NUL`, `CON`...) is reported
  as unreadable instead of as a write outside the checkout.
- Fixed: the home directory was not replaced with `~` in output that prints
  paths with doubled backslashes, such as a Node.js error object.

## 1.0.0 - 2026-12-13

Rewritten engine. Breaking changes from 0.1.0: the baseline no longer runs in
the working tree (use `--baseline-in-place`), and report fields changed.

- Candidates beyond ignored files: untracked files, modified and deleted
  tracked files, environment variables (`--env`, `--isolate-env`)
- CloneParity does not write to the original repository (except the opt-in
  `--baseline-in-place`, `--write-worktreeinclude` and report paths you
  choose): every experiment, including the baseline, runs in a checkout of a
  private bare copy; checkouts, cache and temporary directory must be outside
  the repository
- Linked-worktree layout (`--layout worktree`) and analysis started from a
  linked worktree
- Checkouts are reset and reused between experiments when safe
  (`--fresh-checkouts` to disable); 240 s to 42-57 s on a Django benchmark.
  Reuse is refused, and shared state rebuilt, when a run leaves links,
  read-only entries or changed git state behind
- The private seed has no remote: a `git push` from the command cannot reach
  the original repository
- `--workdir` gets a new private subdirectory; nothing else in it is removed
- Persistent result cache (`--cache-dir`), keyed by the exact command,
  timeout, options and each restored file's size, time, mode and link target
- Verification: repeat runs, one necessity run per item, alternative (OR)
  sources; results are marked confirmed only when every run agrees
- Suggested fix for each required item, labelled as a hint
- Secret detection by content as well as by name, `--allow-secret GLOB`,
  redaction of tokens and secret environment values in reports, home
  directory shown as `~`
- Links: only relative symlinks inside the repository are recreated;
  absolute symlinks and junctions are reported, never written through, and
  removed without following them
- Timeouts and Ctrl+C kill the command's process tree (POSIX session,
  Windows job object); `--setup` command;
  `--repeat` for flaky suites
- Self-contained HTML report
- MCP server (`cloneparity mcp`) for Codex, Claude Code and other clients
- Composite GitHub Action with job summary, outputs and report artifact
- Documentation: CLI, MCP, GitHub Action, validation on real repositories
- `cloneparity verify`: fast yes/no gate (one or two runs) for agents and CI;
  `mode: verify` in the GitHub Action
- Fix categories (`copy`, `commit`, `install`, `build`, `mkdir`, `env`) and a
  fix plan: `.worktreeinclude` lines, setup commands, git commands;
  `--write-worktreeinclude` appends the verified, ignored, non-secret items
- Empty directories are candidates; when a required ignored folder only holds
  stale output, the empty folder alone is tried and reported as `mkdir`
- Files ignored only because Git matches case-insensitively (Windows, macOS)
  are flagged: the same clone behaves differently on Linux
- When even the baseline fails, programs shadowed on `PATH` and tools from
  mixed installations (`javac` and `java` of different JDKs) are reported
- Warnings for required files that contain the checkout's absolute path, for
  environment variables pointing into the repository, and for leaked `GIT_*`
  variables
- OR dependencies: each required item is tested for replacement by other
  local items (`replaceable`)
- Windows: the process tree is held in a job object, so detached grandchildren
  are killed on timeout, Ctrl+C and MCP cancellation
- MCP server: `cloneparity_verify`, compact summaries by default, invalid
  arguments reported as tool errors, cancellation, EOF handling
- Agent Skill (`skills/cloneparity`) and AGENTS.md snippet
- Benchmarks: `benchmarks/run.py` (ten scenarios with real Python, Node.js,
  Rust, .NET and Java toolchains) and `benchmarks/cases.py` (bugs from public
  repositories replayed at the commit before their fix)
- The absolute-path check also matches the repository path as the user
  reached it (through a symlink such as `/var` -> `/private/var` on macOS,
  or a Windows 8.3 short name), not only the resolved path. Found by the
  first macOS and Windows CI run
- Release workflow: PyPI trusted publishing and MCP Registry publication
  (`server.json`) from a published GitHub release, with no stored token
- Usage errors exit 4, not argparse's 2 (which means `inconclusive`);
  `--write-worktreeinclude` writes nothing when the result is not confirmed;
  a temporary directory inside the repository is refused
- `.worktreeinclude` lines no longer start with `/`: Orca skips such lines as
  absolute paths. Paths with an inner `/` stay anchored; an existing `/x` line
  counts as `x`
- Requires Python 3.10 or later. Python 3.9 (end of life since October
  2025) is dropped: on Windows it handled Ctrl+Break only once the running
  command ended (seen in CI)
- Robustness: a verified `broken` result is kept when the budget runs out
  during the alternatives check; a report or `.worktreeinclude` that cannot
  be written exits 4, not 1; an already-ignored `SIGHUP` (`nohup`) stays
  ignored and signal handlers are restored; on Windows, Ctrl+C or Ctrl+Break
  no longer waits for the running command to end (0.3 s instead of 57 s with
  a 60 s command); non-regular files (FIFOs) are not opened by the
  absolute-path scan; a failing `git check-ignore` is not read as a
  case-insensitive match; CloneParity's own git calls keep configuration
  passed through `GIT_CONFIG_COUNT` (e.g. `safe.directory`) while the
  user's command still gets none of it; the content-hash memo now works on
  Windows

## 0.1.0 - 2026-12-13

First release.

- `cloneparity check`: baseline, fresh clone, upper bound, ddmin reduction,
  hierarchical refinement of directories, reproducibility and necessity checks
- `cloneparity list`: candidates, protected secrets and excluded caches
- Secret protection, including files inside ignored directories
- JSON and Markdown reports, exit codes 0 to 4
- GitHub Actions on Linux, macOS and Windows
