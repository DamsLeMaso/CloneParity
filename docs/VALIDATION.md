# Validation

Every number on this page was measured on one machine and can be reproduced
with the commands shown. Nothing here is an estimate.

Machine: Windows 11 Pro, Python 3.13.15, Git 2.55.0.windows.3, SSD.
Times are wall-clock times of the whole `cloneparity check` process.

## 1. A real historical bug: BloomCore PR #2

[Delkay-byte/BloomCore-Engineering-Standards](https://github.com/Delkay-byte/BloomCore-Engineering-Standards)
committed tests whose fixtures were matched by its own `.gitignore`
(`semgrep.json`, `trivy*.json`, `nuclei*.jsonl`). The tests passed on the
author's machine and failed in a fresh clone. The fix, PR #2 (merge commit
`142457730531`), added the three fixtures with a `.gitignore` exception.

Reproduction of the author's state at the parent commit `304099727d58`:

```powershell
git clone https://github.com/Delkay-byte/BloomCore-Engineering-Standards.git bloom
cd bloom
git checkout --detach 304099727d5813237f8030137cb4a6046dcb7f3b
# the three fixtures as they existed locally (taken from the fixed commit)
foreach ($f in 'semgrep.json','trivy.json','nuclei.jsonl') {
  git show "d5213293ad7952f6e1b5941dac5db2c647a2b16f:toolkit/tests/fixtures/$f" |
    Set-Content -Encoding utf8NoBOM "toolkit/tests/fixtures/$f" }
# unrelated ignored local files, as a developer would have
mkdir reports, assessments
Set-Content -Encoding utf8NoBOM reports/app.report.md 'old report'
Set-Content -Encoding utf8NoBOM assessments/scope.local.json '{}'
Set-Content -Encoding utf8NoBOM toolkit/tests/fixtures/zap-report-old.json '{"site": []}'
```

Observed before running CloneParity: `python -I -B -m unittest discover -s toolkit/tests`
fails with 9 errors in a clean checkout and passes (59 tests) with the local files.

```powershell
cloneparity check --html bloom.html -- python -I -B -m unittest discover -s toolkit/tests
```

Result (exit code 1, `broken`, verified):

| Required item | Matches the real fix |
|---|---|
| `toolkit/tests/fixtures/nuclei.jsonl` | yes |
| `toolkit/tests/fixtures/semgrep.json` | yes |
| `toolkit/tests/fixtures/trivy.json` | yes |

The three unrelated ignored files were correctly left out. 22 experiments:
baseline, fresh checkout, 15 reduction/refinement runs, 2 repeat runs of the
set alone, 3 necessity runs (one per item) and 1 alternatives run.
The original working tree was identical before and after (hash of every file,
and `git status --porcelain` empty).

| Run | Wall time |
|---|---:|
| first run on the machine (cold file cache, antivirus scanning new files) | 83.9 s |
| warm runs, new checkout per experiment (`--fresh-checkouts`) | 20.3 s, 26.0 s, 20.6 s |
| warm runs, checkout reuse (default) | 26.7 s, 26.0 s |
| `--cache-dir` first run / second run | 20.4 s / 5.6 s |

Each experiment runs the 59-test suite (about 0.7 s), so most of the time is
the command itself. On this small repository, reuse brings no gain: a new
checkout costs about as much as the checks that make reuse safe.

## 2. Large repository: Django

[django/django](https://github.com/django/django) at its default branch on
2026-12-13: 7,109 tracked files, 277 MiB pack. Simulated local state:
3,000 untracked files in `.venv/`, 2,000 ignored files in `scratch/` across
20 directories, and one of them needed by the command. The command does not
run Django code:

```powershell
cloneparity check -- python -c "import os,sys; sys.exit(0 if os.path.exists('scratch/d13/f042.txt') else 1)"
```

Every run found exactly `scratch/d13/f042.txt`, verified, in 24 experiments.

| Mode | clone layout | worktree layout |
|---|---:|---:|
| new checkout per experiment (0.1.0 behaviour, now `--fresh-checkouts`) | 240.5 s | 191.8 s |
| checkout reused and reset in place (default) | 44.2 s, 56.6 s | 42.4 s, 49.2 s |

Cost of one step on this repository: new checkout 6.1 s, removal 2.4 s,
`git clean -ffdx` + `git reset --hard` 0.6 s, private seed creation 0.7 s.
Safety checks before each reuse: scan of the checkout for links and read-only
entries 0.25 s, git state of the checkout and of the seed 0.2 s each.

Reuse is skipped automatically, and a new checkout is made, when a run leaves
a symbolic link, junction or read-only entry in the checkout, writes in a
submodule path, or changes its git state (HEAD or its branch, refs,
configuration, hooks, info files, shallow boundary, skip-worktree and
assume-unchanged flags). If the run changed state shared with the private seed
(a push, refs of a linked worktree), the seed is rebuilt. Tests run commands
that tag, attach HEAD to a branch, make a tracked file read-only and push, in
both layouts; each of these tests fails when the corresponding protection is
disabled.

## 3. Test suite

`python -m unittest discover -s tests` (36 tests) passes on this machine with
Python 3.11.15, 3.12.13, 3.13.15 and 3.14.7. The suite covers, among others:

- the original repository is byte-for-byte unchanged after an analysis;
- AND, OR and nested dependencies, directory refinement;
- untracked, modified and deleted files, environment variables, `--isolate-env`;
- secrets detected by name and by content (unconventional names), never copied,
  values redacted from reports, home directory shown as `~`;
- a flaky command yields an unconfirmed result;
- timeout kills grandchild processes;
- symlinks inside and outside the repository, Windows junctions;
- interruption, experiment budget, setup failure, persistent cache;
- worktree layout and analysis started from a linked worktree;
- CLI exit codes, Markdown/JSON/HTML reports (HTML escaping), MCP protocol.

The GitHub Actions matrix (Linux, macOS, Windows × Python 3.9 and 3.13, and
the Action itself on the three systems) is defined in
`.github/workflows/ci.yml`; see the repository's Actions tab for its runs.
