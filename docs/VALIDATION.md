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

## 3. Real bugs from public repositories

`benchmarks/cases.py` replays bugs found on GitHub. Each bug was a "file that
was never committed" fix. The script clones the repository and checks out the
commit before the fix (P). It then recreates the author's local state by taking
the missing file from the fix commit (F), and runs `cloneparity check` with
the project's own build or test command. A case passes when the required set
equals the file or folder that the fix provided. The cases were found and
checked one by one through the GitHub API; the SHAs are in the script.

```powershell
python benchmarks/cases.py --workdir C:\tmp\cases --markdown cases.md   # --only NAME to run one
```

| Case | Language | Missing in a fresh clone | Status on this machine |
|---|---|---|---|
| [BloomCore #2](https://github.com/Delkay-byte/BloomCore-Engineering-Standards) | Python | 3 fixtures matched by `*.json` / `*.jsonl` rules | **pass**: exactly the 3 files, 22 experiments (section 1) |
| [pqcscan #2](https://github.com/kosa8ai/pqcscan/pull/2) | Python | a fixture under a nested `.gitignore` | **pass**: exactly `tests/fixtures/ignored/should_not_scan.py`, 5 experiments, 5.1 s |
| [KISS #810](https://github.com/ThinkersJournal/KISS/pull/810) | Rust | ignored `conformance/Cargo.lock`, needed by `cargo --locked` | **pass**: exactly that file, 5 experiments, 4.3 s |
| [swarmcraft #6](https://github.com/mafk21/swarmcraft/pull/6) | JavaScript | ignored `.tmp/` folder, which a script writes into before importing from it | partial. Before the empty-folder probe, the stale file inside was reported (`.tmp/data-test.mjs`, 5 experiments, 38.3 s). The fix needs only the folder, so CloneParity now tries the empty folder alone and reports `mkdir`. That behaviour is covered by a unit test, but this case has not been re-run since. |
| [ferrite #601](https://github.com/FerriteFW/ferrite/pull/601) | Rust | `include_bytes!` of a `.bin` file caught by `*.bin` | scripted, not run yet |
| [aider 0d4b6b6](https://github.com/Aider-AI/aider/commit/0d4b6b6885efde93635644a37613643050e9fcfc) | Python | three new modules never added | scripted, not run yet |
| [gpx-utility-analyzer #9](https://github.com/jchable/gpx-utility-analyzer/pull/9) | C# | source folder `Data/` hidden by the rule `api/data/` (case-insensitive matching) | scripted, not run yet; the case-insensitive flag is covered by a unit test |
| [siyuan-assetfeed #1](https://github.com/assetfeed/siyuan-assetfeed/pull/1) | TypeScript | `src/index.css` hidden by an unanchored `index.css` rule | scripted, not run yet |

Cases that were examined and not kept:

- aibox: the test fails on Windows for an unrelated POSIX reason.
- esphome (two cases), arclang, Game-Lab, rtogtor and rgt-vault were
  confirmed through the API only and not scripted. Reasons:
  - esphome needs a dependency install that takes several minutes;
  - arclang needs a cold `cargo test` of several minutes;
  - Game-Lab is a 121 MB repository;
  - rtogtor has no established command;
  - rgt-vault needs Go, which is not installed on this machine.
- None of the bugs found came from an environment variable. The env-variable
  detection is therefore validated only on synthetic scenarios (section 4).

## 4. Multi-language benchmark

`benchmarks/run.py` builds ten small repositories, each with one known hidden
dependency, and uses the real toolchain of the language. A scenario passes
when CloneParity reports exactly that dependency and nothing else. Scenarios
whose toolchain is missing are skipped, not counted as passing.

```powershell
python benchmarks/run.py --markdown bench.md
```

Result on 2026-12-13 (Windows 11, Python 3.13.15, real toolchains: Node 24, Cargo, .NET 10, javac 21): **10 of 10 pass**.

| Scenario | Language | Outcome | Causes found (fix) | Experiments | Time |
|---|---|---|---|---|---|
| python-fixture-ignored-by-glob | Python | pass | `tests/fixtures/orders.json` (commit) | 11 | 7.6 s |
| python-env-variable | Python | pass | `BENCH_API_URL` (env) | 7 | 4.9 s |
| python-local-edit-not-committed | Python | pass | `calc.py` (commit) | 7 | 4.8 s |
| node-untracked-module | Node.js | pass | `lib/slug.js` (commit) | 8 | 4.8 s |
| node-generated-file | Node.js | pass | `dist/version.js` (build) | 8 | 4.7 s |
| rust-include-str-ignored-asset | Rust | pass | `assets/banner.local.txt` (copy) | 10 | 7.8 s |
| dotnet-appsettings-local | .NET | pass | `appsettings.Local.json` (copy) | 5 | 11.9 s |
| java-local-properties | Java | pass | `local.properties` (copy) | 5 | 5.8 s |
| absolute-path-in-copied-config | Python | pass | `local.cfg` (copy) | 5 | 3.4 s |
| or-dependency | Python | pass | `ci.ini` (copy) | 8 | 4.9 s |

## 5. Test suite

`python -m unittest discover -s tests` (57 tests, 5 to 10 minutes) passes on
this machine (Windows 11) with Python 3.11.15, 3.12.13, 3.13.15 and 3.14.7.
The suite covers, among others:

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
- empty output folders (fix `mkdir`), files ignored only on a case-insensitive
  file system, programs shadowed on `PATH` after a baseline failure;
- `verify` (fresh pass, broken, baseline failure), `--write-worktreeinclude`;
- budget exhausted during the alternatives check (verdict kept), a report
  that cannot be written (exit 4), Ctrl+Break on Windows during a 60 s
  command (exit 130 in under 20 s; 0.3 s measured, 57 s before the fix);
- CLI exit codes, Markdown/JSON/HTML reports (HTML escaping), MCP protocol
  (cancellation, EOF, invalid arguments as `isError`, progress).

## 6. Platforms: what is and is not demonstrated

| Platform | Status |
|---|---|
| Windows 11, Python 3.11-3.14 | Demonstrated: the test suite, the benchmark, the real cases and the MCP client test on this page all ran there. |
| Python 3.9 and 3.10 | Not run (no interpreter on this machine). The sources parse with the 3.9 grammar (`ast.parse(..., feature_version=(3, 9))`), and no later standard-library API is used, as far as a search shows. |
| Linux, macOS | **Not demonstrated.** The code has POSIX paths: process groups with `killpg`, `start_new_session`, exec-bit checks and symlinks without admin rights. The test suite has POSIX-specific assertions. None of it has run on those systems yet. |

The GitHub Actions matrix (Linux, macOS, Windows × Python 3.9 and 3.13, plus
the Action itself on the three systems) is defined in
`.github/workflows/ci.yml`. Its first run on 2026-12-13 did not start,
because of a billing lock on the GitHub account. No Linux or macOS result
exists yet. Free alternatives were considered:

- WSL or Docker on this machine: neither is installed, and installing them
  needs the owner's approval;
- another hosted CI (GitLab CI, CircleCI...): needs an account created by
  the owner.

Until one of these runs, treat Linux and macOS support as expected but
unverified.
