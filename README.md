# CloneParity

**Your project works. But does a fresh clone?**

CloneParity finds the local state that your build or test suite silently
depends on: the fixture that a `.gitignore` rule kept out of the repository,
a helper file you never `git add`-ed, an uncommitted edit, an environment
variable set in your shell profile. Such state makes a project pass on your
machine and fail for every new contributor and CI runner.

Running your tests in a fresh clone tells you *that* something is missing.
CloneParity tells you *what*: it restores your local items in fresh
checkouts in controlled combinations and reduces them with delta debugging to
a **small, verified set of required items**, each with a suggested fix.

- Never runs anything in your working tree, and never writes to it
- Ignored files, untracked files, local modifications and deletions, environment variables
- Secrets detected by name and by content are never copied, and never appear in reports
- Markdown, JSON and self-contained HTML reports, CI-friendly exit codes
- CLI, [GitHub Action](docs/GITHUB_ACTION.md) and [MCP server](docs/MCP.md) for coding agents (Codex, Claude Code, ...)
- No dependencies: Python 3.9+ and Git, on Linux, macOS and Windows

## A real example

[BloomCore-Engineering-Standards](https://github.com/Delkay-byte/BloomCore-Engineering-Standards)
committed tests whose fixtures were excluded by its own `.gitignore`. The suite
passed for the author and failed in any fresh clone, until PR #2 committed
the three fixtures. With the author's local state recreated at the commit
before the fix, alongside unrelated ignored files:

```console
$ cloneparity check -- python -I -B -m unittest discover -s toolkit/tests
candidates: 6 ignored; 0 withheld as secret, 0 excluded
[  1] PASS       baseline: checkout + all local state (6 item(s), 0.9s)
[  2] FAIL       fresh checkout, no local state (0 item(s), 0.7s)
[  3] FAIL       reduce (3 item(s), 0.7s)
...
BROKEN: A fresh checkout fails. Restoring 3 local item(s) makes it pass. Verified: the set passes on its own and every item is necessary.
  required ignored: toolkit/tests/fixtures/nuclei.jsonl
    suggestion: Test data is ignored by a `.gitignore` rule: commit it, e.g. add `!toolkit/tests/fixtures/nuclei.jsonl` after the matching rule (check with `git check-ignore -v`).
  required ignored: toolkit/tests/fixtures/semgrep.json
    suggestion: ...
  required ignored: toolkit/tests/fixtures/trivy.json
    suggestion: ...
```

These are exactly the three files of the real fix, found in 22 experiments
(about 20 s on a laptop). Exact steps, timings and a Django-sized benchmark
are in [docs/VALIDATION.md](docs/VALIDATION.md).

## Install

```bash
pip install git+https://github.com/DamsLeMaso/CloneParity
```

Or run it from a checkout without installing: `python -m cloneparity ...`.

## Usage

```bash
cd my-project
cloneparity check -- python -m pytest -q
cloneparity check --setup "npm ci" --html report.html -- npm test
cloneparity check --isolate-env -- make test   # also look for needed environment variables
cloneparity list                                # what a fresh clone would not have; runs nothing
```

A single argument after `--` is run by the shell (`cloneparity check -- "make test && make lint"`).
All options: [docs/CLI.md](docs/CLI.md).

| Exit code | Status | Meaning |
|---:|---|---|
| 0 | `parity` | A fresh checkout passes on its own. |
| 1 | `broken` | A fresh checkout fails; the required local items were isolated. |
| 2 | `inconclusive` | Local state does not explain the failure, a needed item was withheld as a secret, or the budget ran out. |
| 3 | `baseline_failed` | The command fails even with all local state restored. |
| 4 | error | Usage or Git error. |
| 130 | `interrupted` | Ctrl+C; the report covers the experiments finished so far. |

## How it works

1. **Snapshot.** List what a fresh clone of `HEAD` lacks: ignored and untracked
   paths, modified and deleted tracked files, and, on request, environment
   variables. A fully ignored directory is one candidate. Caches are excluded
   and secret-looking files are withheld.
2. **Baseline.** Run the command in a private checkout with *all* that local
   state restored. Your working tree is only read.
3. **Fresh checkout.** Run it with no local state. If it passes: parity.
4. **Reduction.** *ddmin* (Zeller's delta debugging) finds a passing subset
   from which no single item can be removed, then required directories are
   narrowed down to the files inside them that matter.
5. **Verification.** Run the set alone again (`--verify-runs`) and once
   without each of its items. The result is *confirmed* only if every run
   agrees; a flaky command gives an unconfirmed result, never a false cause.
6. **Alternatives.** One more run with every *other* candidate tells you
   whether the project could also pass with different files (an OR dependency).

The set found is **1-minimal**: every item in it is necessary. It is one
sufficient set, not necessarily the smallest possible one, and the report
says so. Suggested fixes are hints derived from the kind and name of each
item, not verified diagnoses.

Each experiment runs in a checkout made from a private bare copy of the
repository (an independent clone, or a linked worktree with `--layout worktree`).
A checkout is reset and reused between experiments when it is safe, which on
Django cut a 24-experiment analysis from 240 s to 42-57 s; results can be cached
across runs with `--cache-dir`.

## Safety

- **Your repository is not modified.** The baseline runs in a copy; the
  working tree, index, refs, configuration and hooks of your repository are
  only read. Checkouts and the cache must live outside the repository. The
  test suite checks that a repository is byte-for-byte unchanged after an
  analysis. `--baseline-in-place` is the only opt-in exception. The private
  copy has no remote, so a `git push` run by your command cannot reach your
  repository.
- **Checkout reuse.** A checkout is reset (`git clean -ffdx`, `git reset --hard`)
  and reused only if the run left no link, junction or read-only entry in it,
  nothing in a submodule path, and the same HEAD, branch, refs, configuration,
  hooks, shallow boundary and index flags. Otherwise it is deleted; if the
  command changed state shared with the private copy (a push, or refs of a
  linked worktree), that copy is rebuilt. Tools that cache by absolute path
  outside the repository see the same path in successive experiments; use
  `--fresh-checkouts` if that matters.
- **Work directory.** Each analysis creates its own new directory (inside
  `--workdir` when given) and removes only that directory.
- **Links.** Symlinks and Windows junctions are recreated only when they
  point inside the repository (`--allow-external-links` to change this).
  CloneParity never writes through a link, and a checkout that the command
  filled with links is deleted rather than reused.
- **Secrets.** Files such as `.env`, `*.pem`, `id_rsa`, `.npmrc`,
  `credentials.json`, `*.tfvars` and any file whose content contains a private
  key, cloud or API token, credentials in a URL or a `password = ...`
  assignment are never copied, whatever their name. Environment variables
  appear in reports by name only; the values of variables named like
  `*TOKEN*`, `*SECRET*` or `*PASSWORD*` and any detected token are redacted
  from command output. Your home directory is shown as `~`. Use `--allow-secret GLOB` for a fixture that only looks like a secret.
- **Processes.** Each run has a timeout (`--timeout`); on timeout or Ctrl+C
  the whole process tree is killed and temporary checkouts are deleted.

**What is not isolated.** CloneParity is not a sandbox. Your command runs as
you, with your network access, your home directory, your installed tools and
any absolute path it chooses to use. A command that writes to `~/.cache` or
to an absolute path in your repository can still do so. Review commands as you
would before running them yourself, and use a container or a CI runner for
untrusted code. Reports contain the last lines of each run's output, with
detected secrets redacted; review a report before sharing it if your command
prints sensitive data (`--no-output` leaves output out).

## Limitations

- Dependencies outside the repository (global tools, files in your home
  directory, services) are out of scope, except environment variables.
- Large untracked directories such as `.venv` or `node_modules` are candidates
  and copied as a whole. Exclude them (`--exclude .venv`) and install
  dependencies with `--setup` instead when that is how your project builds.
- Submodule contents are not restored.
- Each experiment runs your command once (`--repeat` to run it more). The
  analyses in [docs/VALIDATION.md](docs/VALIDATION.md) took 13 to 24
  experiments; plan for a multiple of your command's duration.

## Development

```bash
python -m unittest discover -s tests -v
python examples/demo.py --out docs   # regenerates docs/demo-report.{md,json,html}
```

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## License

MIT, see [LICENSE](LICENSE).
