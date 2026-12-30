# Command line

```
cloneparity -- COMMAND [ARGS...]                  (short for check)
cloneparity verify [options] -- COMMAND [ARGS...]
cloneparity check  [options] -- COMMAND [ARGS...]
cloneparity list   [options] [--json]
cloneparity mcp
cloneparity map      [options]
cloneparity search   QUERY [options]
cloneparity symbol   NAME [options]
cloneparity ast      PATTERN [options]
cloneparity context  QUERY [options]
```

- `verify` is the fast gate. It runs the command once in a fresh checkout of
  `HEAD`. If that fails, it runs it once more with all local state, to tell
  `broken` (depends on something not committed) from `baseline_failed`
  (fails anyway).
- `check` runs the full analysis and names the required items. When the
  command fails with all local state but passes in a fresh checkout, it names
  instead the local items that break it (`baseline_failed`, causes with
  `"effect": "breaks"` and fix `clean`, `restore` or `unset`).
- `list` shows what a fresh clone would not have and runs nothing; `--json`
  prints it as JSON for scripts.
- `mcp` starts the [MCP server](MCP.md).

`verify` accepts the options of `check` that make sense for one or two runs:
candidates, `--setup`, `--sibling`, `--timeout`, `--repeat`, `--layout`,
`--fresh-checkouts`, `--allow-external-links`, `--cache-dir`, `--workdir`,
`--keep-workdir`, reports, `--no-output` and `--quiet`. It rejects the
search options (`--max-experiments`, `--verify-runs`, `--no-refine`,
`--no-alternatives`, `--skip-baseline`, `--baseline-in-place`,
`--write-worktreeinclude`, `--fix`) with exit code 4.

`cloneparity check` or `verify` without a command runs the one saved by
`cloneparity init`, else the usual test command of the folder (`npm test` when
`package.json` has a test script, `python -m pytest -q`, or `uv run python -m
pytest -q` with a `uv.lock`, `cargo test`...). A lock file that `.gitignore`
leaves out is not used, because a clone does not have it. It
says which one and why. When there are several, or none, it runs nothing and
exits with 4; so does `check --` with nothing after it.

`cloneparity` alone prints a short guide with that test command. It runs
nothing and exits with 4. `--help` lists the main commands, `--help-all` the
advanced and experimental ones too.

`check --fix` acts only on a confirmed result. It stages (`git add`) the
required files that belong in the repository and lists required local
configuration in `.worktreeinclude`, then prints what it did, how to undo it
and what is left to do. It never commits or deletes, and it leaves to you
secret-looking files (even with `--allow-secret`), folders, files over 10 MB
and files that already have different staged changes. The exit code stays that
of the analysis: 1 until the changes are committed.

The command comes after `--`. With several arguments it is run directly; with
a single argument it is run by the shell, so `-- "npm ci && npm test"` works.
It runs with `CLONEPARITY=1` set, in the folder of each checkout that matches
the one you are in (`packages/web` in a monorepo), or at the root of the
checkout with `--repo PATH`. `--cwd DIR` chooses another folder, `--cwd .` the root.

In a terminal, `check` and `verify` show one progress line and a result in plain
language. Pipes, CI logs and agents get the detailed log and a stable text.
Set `CLONEPARITY_SCREEN=0` or `1` to choose. For scripts, use `--json`.

## Choosing candidates (`check` and `list`)

| Option | Meaning |
|---|---|
| `--repo PATH` | Repository to analyze (default `.`). A linked worktree works too. |
| `--only KIND` | Restrict to `ignored`, `untracked` or `changes` (modified and deleted tracked files). Repeatable. |
| `--exclude GLOB` | Never consider matching paths. Matched against the path and each of its segments. Repeatable. |
| `--no-default-excludes` | Also consider caches (`__pycache__`, `*.pyc`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.tox`, `.nox`, `.idea`, `.vscode`, `.vs`, OS metadata, editor backups). |
| `--env NAME` | Also test whether the command needs this environment variable. Repeatable. |
| `--isolate-env` | Run with a minimal environment (`PATH`, `HOME`, temporary directories, locale and Windows system variables); every other variable becomes a candidate. |
| `--allow-secret GLOB` | Copy matching paths even if they look like secrets (for test fixtures). Repeatable. |
| `--allow-secrets` | Disable secret protection entirely. Not recommended. |
| `--no-content-scan` | Detect secrets by file name only. |

## Running (`check`)

| Option | Default | Meaning |
|---|---|---|
| `--setup CMD` | | Shell command run in each checkout before the command, e.g. `npm ci`. Its failure is reported separately. |
| `--cwd DIR` | current folder | Folder where `--setup` and the command run, relative to the repository root. With `--repo`, the default is the root. |
| `--sibling NAME[=PATH]` | | Give each checkout a sibling repository at `../NAME`, for builds that read a neighbouring repository (`../shared-lib`). PATH defaults to `../NAME` next to your repository and must be a Git repository's root. Each checkout sees a fresh clone of that repository's `HEAD`, reset before every experiment; its uncommitted files are not included (a warning lists how many). Repeatable. |
| `--timeout S` | 600 | Seconds per run; the command's process tree is killed on timeout. |
| `--max-experiments N` | 200 | Budget. When exhausted the result is `inconclusive`. |
| `--verify-runs N` | 2 | Extra runs of the final set alone, to detect flaky results. |
| `--repeat N` | 1 | Run the command N times per experiment; it passes only if every run passes. For flaky suites. |
| `--layout clone\|worktree` | `clone` | Independent clones or linked worktrees of a private bare copy. Worktrees are faster on large repositories. |
| `--fresh-checkouts` | | New checkout for every experiment instead of resetting one in place. Slower; use it if you suspect that the in-place reset (`git clean -ffdx`, `git reset --hard`) misses something your command changed. A checkout whose Git metadata changed or that contains links is always replaced. |
| `--allow-external-links` | | Recreate symlinks that point outside the repository. |
| `--no-refine` | | Report required directories whole. |
| `--no-alternatives` | | Skip the run that looks for alternative (OR) sources. |
| `--skip-baseline` | | Do not first check that the command passes with all local state. |
| `--baseline-in-place` | | Also run the command once in your real working tree. **It may modify it.** |
| `--cache-dir DIR` | | Reuse results across runs. The key covers: the commit; the exact command and setup (a string and an argument list differ); the timeout and options; the content, permission bits and link target of every restored file (content hashes are memoized by size and modification time); the hashed values of toolchain variables (`PATH`, `JAVA_HOME`, `VIRTUAL_ENV`...) and of tested variables; and the path, size and time of the first program of the command and of the setup. It does not see other changes outside the repository, such as a system library or a global config file: delete the directory after one. Must be outside the repository. |
| `--workdir DIR` | temp dir | Parent of the analysis's own new `cp-*` directory, the only thing removed afterwards. Must be outside the repository. |
| `--keep-workdir` | | Keep checkouts and per-run logs for inspection. |
| `--json FILE`, `--markdown FILE`, `--html FILE` | | Reports. The HTML report is a single file with no external resources. |
| `--no-output` | | Leave command output out of reports. |
| `--quiet` | | No progress on stderr. |
| `--write-worktreeinclude` | | After a confirmed `broken` result (nothing is written otherwise), append the `copy` items (ignored, non-secret files) to the repository's `.worktreeinclude`, keeping existing lines. This is the only option besides `--baseline-in-place` that writes to your repository. |

## Code understanding (`map`, `search`, `symbol`, `ast`, `context`)

Experimental, read-only, zero-dependency commands backed by the engine
described in [CODE-UNDERSTANDING.md](CODE-UNDERSTANDING.md). They never import
or execute the analysed code.

| Command | Meaning |
|---|---|
| `map` | Bounded repository map of languages, files and symbols. |
| `search QUERY` | Hybrid BM25F + symbol/path/graph search. Query accepts `lang:`, `kind:` and `path:` filters. |
| `symbol NAME` | Locate a symbol by name/qualified name and show bounded detail. |
| `ast PATTERN` | Python AST patterns (`$name`, `$*name`) or token patterns for other languages. |
| `context QUERY` | Progressive task context with optional `--focus` and dependency hints. |

Common options: `--repo PATH`, repeatable `--include GLOB`/`--exclude GLOB`,
`--json`, `--budget N` (clamped to 64..200000), `--detail
summary|signature|snippet|code`, `--fusion rrf|weighted` (default `rrf`),
`--language LANG`, `--kind KIND`, `--path PREFIX`, `--limit N`, `--focus
PATH_OR_SYMBOL`, `--no-dependencies`, `--no-dedupe`; `context` also accepts
`--no-architecture`, `--no-recent`, `--recent-commits N` and `--full-code`.
Invalid usage exits with code 4. Tokens are estimated as `ceil(chars / 4)` and
metrics report tokens used, a naive baseline and the saved percentage. The MCP
tools of the same names are documented in [MCP.md](MCP.md).

## Exit codes

| Code | Status |
|---:|---|
| 0 | `parity` |
| 1 | `broken` |
| 2 | `inconclusive` (`check` only) |
| 3 | `baseline_failed` (with `check`, `causes` may list items that break the command and items it needs) |
| 4 | usage, Git or output error (a report or `.worktreeinclude` that cannot be written) |
| 130 | `interrupted` |

Ctrl+C, Ctrl+Break, `SIGTERM` and `SIGHUP` stop the running command and end
with 130.

## JSON report

Top-level fields: `tool`, `version`, `status`, `exit_code`, `message`,
`confirmed`, `minimality`, `repo` (absolute path), `fixes`, `absolute_paths`, `commit`, `command`, `setup`, `environment`, `causes`
(each with `kind`, `path` and `recommendation`), `alternative`, `candidates`,
`withheld`, `suspects` (withheld files that the failing output names, or env files
whose committed template lists a variable that the output reports missing: `path`,
`state`, `experiment`, `variables`, `recommendation`; a lead, never tested), `excluded`, `external_links`, `unreadable`, `warnings`,
`experiments` and `duration`. Paths are relative to the repository, with `/`
separators. The home directory is written as `~`.
