# CloneParity

**Your project works. But does a fresh clone?**

CloneParity finds the git-ignored local files that your build or test suite
silently depends on: the `config/local.json` you created months ago, a
generated file nobody remembers, a fixture that never got committed. These
files make a project pass on your machine and fail for every new contributor
and CI runner.

It runs your command in fresh clones, restores ignored files in controlled
combinations, and reduces them with delta debugging to a **minimal, verified
set of required paths**.

- Zero runtime dependencies (Python 3.9+ and Git)
- Works on Linux, macOS and Windows
- Never copies known secret files unless you allow it
- JSON and Markdown reports, CI-friendly exit codes

## Install

```bash
pip install git+https://github.com/DamsLeMaso/CloneParity
# or, from a checkout:
pip install .
```

You can also run it without installing: `python -m cloneparity ...` from the
repository root.

## Usage

```bash
cd my-project
cloneparity check -- python -m pytest -q
cloneparity check --json report.json --markdown report.md -- npm test
cloneparity check "make test"          # a single argument runs through the shell
cloneparity list                       # show candidates, protected secrets, excluded caches
```

Typical output:

```
[  1] PASS    baseline (original working tree)
[  2] FAIL    fresh clone, no ignored files
[  3] PASS    fresh clone + all ignored candidates
...
BROKEN: A fresh clone fails. 2 ignored path(s) are required to make it pass; result confirmed.
  required: local/a.txt
  required: local/b.txt
```

### Exit codes

| Code | Status | Meaning |
|-----:|--------|---------|
| 0 | `parity` | A fresh clone passes on its own. |
| 1 | `broken` | A fresh clone fails; the required ignored paths were isolated. |
| 2 | `inconclusive` | Ignored files do not explain the failure, secrets were withheld, or the experiment budget ran out. |
| 3 | `baseline_failed` | The command already fails in your working tree. |
| 4 | error | Usage or git error. |

### Options

| Option | Default | Purpose |
|--------|---------|---------|
| `--repo PATH` | `.` | Repository to analyze. |
| `--timeout S` | 600 | Seconds allowed per run. |
| `--max-experiments N` | 200 | Upper bound on runs. |
| `--verify-runs N` | 2 | Re-runs of the minimal set to check reproducibility. |
| `--exclude GLOB` | | Skip matching paths (repeatable). |
| `--no-default-excludes` | | Also consider caches (`__pycache__`, `.pytest_cache`, `.idea`, ...). |
| `--allow-secrets` | off | Allow copying files that look like secrets. |
| `--no-refine` | | Keep required directories whole instead of narrowing them down. |
| `--skip-baseline` | | Do not run the command in your working tree first. |
| `--keep-workdir`, `--workdir DIR` | temp dir | Keep the clones for inspection. |
| `--json FILE`, `--markdown FILE` | | Write reports. |

## How it works

1. **Baseline.** Run the command in your working tree. If it fails there,
   there is nothing to compare.
2. **Fresh clone.** `git clone` the repository (current `HEAD`) into a temporary
   directory and run the command. If it passes, the project has parity.
3. **Candidates.** List ignored paths with
   `git ls-files --others --ignored --exclude-standard --directory`. Fully
   ignored directories are one candidate each, which keeps `node_modules` or
   `.venv` cheap. Caches are excluded and secrets are withheld.
4. **Upper bound.** Restore every candidate in a fresh clone. If it still fails,
   the cause is elsewhere (uncommitted changes, environment, absolute paths).
5. **Reduction.** Run *ddmin* (Zeller's delta debugging) to find a 1-minimal
   passing subset, then refine required directories into their required
   children (hierarchical delta debugging).
6. **Verification.** Re-run the minimal set (`--verify-runs`) and check that
   removing any single path breaks the clone again. Only then is the result
   reported as *confirmed*; otherwise it is flagged as possibly flaky.

Each experiment uses its own independent clone, and results are cached by the
set of restored paths.

## Secret protection

Paths whose name matches a known secret pattern (`.env`, `.env.*`, `*.pem`,
`*.key`, `id_rsa*`, `.npmrc`, `.pypirc`, `credentials.json`, `secrets.*`,
`*.tfvars`, `.aws/`, `.ssh/`, ...) are never copied into clones, including when
they sit inside an ignored directory. Templates such as `.env.example` are not
treated as secrets. The report lists withheld paths by name only, never their
content. Pass `--allow-secrets` to include them.

Reports include the last lines of each run's output. If your command prints
sensitive values, review reports before sharing them.

## Limitations

- Clones contain committed `HEAD` only. Uncommitted changes and untracked,
  non-ignored files are reported as a warning because every clone lacks them.
- The baseline runs in your real working tree, with whatever side effects your
  command has. Use `--skip-baseline` to avoid it.
- Flaky commands can mislead the reduction; verification flags such cases.
- Dependencies outside the repository (global tools, environment variables,
  files in your home directory) are out of scope.

## Demo

`python examples/demo.py` builds a repository with three ignored files, of which
only two are needed, and runs the full analysis. The latest output is in
[docs/demo-report.md](docs/demo-report.md).

## Development

```bash
python -m unittest discover -s tests -v
python examples/demo.py
```

CI runs the tests and the demo on Linux, macOS and Windows with Python 3.9 and
3.13.

## Roadmap

- MCP server so coding agents can check clone parity before opening a PR
- Rust implementation for large repositories
- Detection of dependencies outside the repository (environment variables, home directory files)

## License

MIT, see [LICENSE](LICENSE).
