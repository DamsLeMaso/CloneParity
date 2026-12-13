# Command line

```
cloneparity check [options] -- COMMAND [ARGS...]
cloneparity list  [options]
cloneparity mcp
```

`check` runs the analysis. `list` shows what a fresh clone would not have and
runs nothing. `mcp` starts the [MCP server](MCP.md).

The command comes after `--`. With several arguments it is run directly; with
a single argument it is run by the shell, so `-- "npm ci && npm test"` works.
It runs from the root of each checkout with `CLONEPARITY=1` set.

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
| `--timeout S` | 600 | Seconds per run; the whole process tree is killed on timeout. |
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
| `--cache-dir DIR` | | Reuse results across runs. Keyed by commit, exact command and setup (a string and an argument list differ), timeout, options, and the path, size, modification time, permission bits and link target of every restored file (values of tested environment variables are hashed). It does not see changes outside the repository, such as a new tool version: delete the directory after one. Must be outside the repository. |
| `--workdir DIR` | temp dir | Parent of the analysis's own new `cp-*` directory, the only thing removed afterwards. Must be outside the repository. |
| `--keep-workdir` | | Keep checkouts and per-run logs for inspection. |
| `--json FILE`, `--markdown FILE`, `--html FILE` | | Reports. The HTML report is a single file with no external resources. |
| `--no-output` | | Leave command output out of reports. |
| `--quiet` | | No progress on stderr. |

## Exit codes

| Code | Status |
|---:|---|
| 0 | `parity` |
| 1 | `broken` |
| 2 | `inconclusive` |
| 3 | `baseline_failed` |
| 4 | usage or Git error |
| 130 | `interrupted` |

## JSON report

Top-level fields: `tool`, `version`, `status`, `exit_code`, `message`,
`confirmed`, `minimality`, `repo`, `commit`, `command`, `setup`, `environment`, `causes`
(each with `kind`, `path` and `recommendation`), `alternative`, `candidates`,
`withheld`, `excluded`, `external_links`, `unreadable`, `warnings`,
`experiments` and `duration`. Paths are relative to the repository, with `/`
separators. The home directory is written as `~`.
