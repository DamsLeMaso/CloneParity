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

The three unrelated ignored files were correctly left out. 22 experiments in
all: baseline, fresh checkout, reduction and refinement runs, 2 repeat runs
of the set alone, 3 necessity runs (one per item) and the alternatives check.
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
equals the file or folder that the fix provided, and the result is confirmed.
The cases were found and checked one by one through the GitHub API; the SHAs
are in the script.

Decoys keep the test honest: without them, the missing file is often the only
local item, and finding it is trivial. Before each run the script adds an
untracked note (`cp-decoy-notes.md`), an untracked folder with a file
(`cp-decoy-scratch/output.txt`) and an uncommitted edit to the README. All
three are candidates CloneParity must test and leave out. The script removes
them afterwards; `git status` of every clone was empty after the runs below.

```powershell
python benchmarks/cases.py --workdir C:\tmp\cases --markdown cases.md   # --only NAME to run one
```

Result on 2026-12-13 (Windows 11, Python 3.13.15, with decoys): **the 7
scripted cases pass**: each reports exactly the expected items, confirmed,
and none of the decoys. BloomCore (section 1, run by hand, no decoys) makes 8
real bugs. The 7 cases ran at the same time (one process each, on a 32-core
machine, 453 s wall time), so the times include the projects' own builds
(Cargo, npm, dotnet, pytest) competing for the machine; they are not
single-run timings. Under that load the aider case once came out
unconfirmed (one repeat run disagreed) with the right 3 modules; run alone
it passed, confirmed (row below).

| Case | Language | Missing in a fresh clone | Required items found (fix) | Experiments | Time |
|---|---|---|---|---|---|
| [BloomCore #2](https://github.com/Delkay-byte/BloomCore-Engineering-Standards) | Python | 3 fixtures matched by `*.json` / `*.jsonl` rules | exactly the 3 files (section 1) | 22 | see section 1 |
| [ferrite #601](https://github.com/FerriteFW/ferrite/pull/601) | Rust | `include_bytes!` of a `.bin` file caught by `*.bin` | `tools/aprs-symbols/aprs-symbols.bin` (copy) | 8 | 52.1 s |
| [aider 0d4b6b6](https://github.com/Aider-AI/aider/commit/0d4b6b6885efde93635644a37613643050e9fcfc) | Python | three new modules never added | the 3 modules (commit) | 29 | 193.3 s (alone) |
| [gpx-utility-analyzer #9](https://github.com/jchable/gpx-utility-analyzer/pull/9) | C# | source folder `Data/` hidden by the rule `api/data/` (case-insensitive matching) | `ui/api/Data/AppDbContext.cs` (commit), flagged `case_insensitive_ignore` with the rule `ui/.gitignore:4:api/data/` | 9 | 47.4 s |
| [siyuan-assetfeed #1](https://github.com/assetfeed/siyuan-assetfeed/pull/1) | TypeScript | `src/index.css` hidden by an unanchored `index.css` rule | `src/index.css` (copy) | 8 | 125.2 s |
| [pqcscan #2](https://github.com/kosa8ai/pqcscan/pull/2) | Python | a fixture under a nested `.gitignore` | `tests/fixtures/ignored/should_not_scan.py` (commit) | 9 | 13.7 s |
| [KISS #810](https://github.com/ThinkersJournal/KISS/pull/810) | Rust | ignored `conformance/Cargo.lock`, needed by `cargo --locked` | `conformance/Cargo.lock` (copy) | 8 | 10.6 s |
| [swarmcraft #6](https://github.com/mafk21/swarmcraft/pull/6) | JavaScript | ignored `.tmp/` folder, which a script writes into before importing from it | `.tmp` (mkdir): the empty folder alone, not the stale file inside | 9 | 139.3 s |

Four more cases were found through the GitHub API on 2026-12-13 and added
to the script, but **have not been run yet**. Each one was checked only by
reading the code at the parent commit:

| Case | Language | Missing in a fresh clone | Status |
|---|---|---|---|
| [HerrGeneral #23](https://github.com/C0deve/HerrGeneral/pull/23) | C# | source folder `Log/` hidden by the Visual Studio rule `[Ll]og/` | scripted, not run |
| [proxymock 6e22ddd](https://github.com/puneetsharma997/proxymock/commit/6e22dddf926fd97987bfd53e4526187807d26afd) | TypeScript | source folder `src/api/logs/` hidden by an unanchored `logs` rule | scripted, not run |
| [personal-portfolio 9d37144](https://github.com/Konstantin-S06/personal-portfolio/commit/9d371445b4de897b7f10eb5663f59149dc144d0f) | TypeScript | `src/lib/` hidden by `lib/` from a Python `.gitignore` template | scripted, not run |
| [trs398-platform 2205c25](https://github.com/kir0000/trs398-platform/commit/2205c2594a80d7fd3221eb013e8d5a991ac1b310) | Python | a test's reference SQL under `tests/data/`, hidden by `data/` | scripted, not run |

For gpx the fix commit added the whole folder; CloneParity names the one
file inside it that the build needs, and the script counts a found path
inside the expected folder as a match.

Cases that were examined and not kept:

- aibox: the test fails on Windows for an unrelated POSIX reason.
- compendium (a test fixture restored from its fix commit): the section's
  own suite still fails once on Windows, because the demo writes its trace
  in text mode and the check compares lines ending in `\r`. Without a
  clean pass/fail on this machine, the case is left out.
- esphome (two cases), arclang, Game-Lab, rtogtor and rgt-vault were
  confirmed through the API only and not scripted. Reasons:
  - esphome needs a dependency install that takes several minutes;
  - arclang needs a cold `cargo test` of several minutes;
  - Game-Lab is a 121 MB repository;
  - rtogtor has no established command;
  - rgt-vault needs Go, which is not installed on this machine.
- None of the bugs found came from an environment variable. The env-variable
  detection is therefore validated only on synthetic scenarios (section 4).

### A test suite hidden by its own rule

[d3v-shailu/tktkscraper 6477af0](https://github.com/d3v-shailu/tktkscraper/commit/6477af089),
"track worker test suite (was gitignored, caused empty CI run)": a `tests`
line in `worker/.gitignore` hid the whole `worker/tests` folder (19 files).
At the parent commit, `python -m pytest` in `worker/` collects nothing in a
fresh clone (exit code 5) and passes 175 tests on the author's machine. The
19 files were restored from the fix commit, unstaged, plus the usual three
decoys. Run by hand in a separate virtualenv with the worker's dependencies,
with the GitHub tokens removed from the environment; the tests mock every
network call.

```powershell
cloneparity check --repo tktkscraper -- "cd worker && python -m pytest"
```

| CloneParity | Required items (fix) | Suggested fix | Experiments | Time |
|---|---|---|---|---|
| 1.1.0 | `conftest.py`, `helpers.py`, `test_analytics.py` under `worker/tests` (copy) | list the 3 files in `.worktreeinclude` | 33 | 48 s |
| folder rule reported | the same 3 files (commit) | remove or narrow `worker/.gitignore:2:tests`, then `git add -- worker/tests` | 33 | 75 s |

The 3 files are a 1-minimal set: pytest passes as soon as one test module
and its helpers are there. 1.1.0 proved the right thing and advised the
wrong one: a copy into agent worktrees would have left CI without tests,
and a `!` exception in `.gitignore` cannot re-include a file under an
ignored folder. The report now names the topmost ignored folder and its
rule, and files under a `tests`/`spec` folder count as code to commit. The
suggested fix is the one the author made. No decoy was reported. Windows 11,
Python 3.13.15, pytest 9, 2026-12-14.

### Reverse mode: local state that breaks the command

This one is a scenario, not a reported bug: the local state is synthetic,
the project and its command are real. At pqcscan's fix commit a fresh clone
passes; the script adds an untracked, half-written test file (an import of a
name that does not exist yet) plus the usual decoys, so the suite fails
locally only.

```powershell
python benchmarks/cases.py --workdir DIR --only pqcscan-leftover-test
```

| Case | Language | Local state | Items found (fix) | Experiments | Time |
|---|---|---|---|---|---|
| pqcscan-leftover-test | Python | untracked `tests/test_wip_tls.py` among 3 decoys | `tests/test_wip_tls.py` (clean), status `baseline_failed`, confirmed | 9 | 10.3 s |

Run on 2026-12-13, Windows 11, Python 3.13.15, together with the pqcscan
case above (pass, 9 experiments, 16.7 s).

### Reverse mode on a reported bug

[keithpickering/dividedworld#1149](https://github.com/keithpickering/dividedworld/issues/1149),
open: `tools/check-licenses.mjs` walks the tree and skips only
`node_modules`, so an ignored `web/dist` left by a local build makes it fail
while CI passes. Shallow clone at c04d22b (6,197 tracked files, 486 MB).
`web/dist` was simulated, not built: a copy of the UI's public folder (the
folder Vite copies into `dist`) plus six hashed files under `web/dist/assets`,
19 files in all. Decoys: an untracked file, an untracked folder, an edit to
`README.md`. The clean clone passes (464 media files declared); the tree
fails with 16 faults.

```powershell
cloneparity check --repo dividedworld -- node tools/check-licenses.mjs
```

| CloneParity | Result | Experiments | Time |
|---|---|---|---|
| 1.1.0 | `web/dist/apple-touch-icon.png` (clean), confirmed | 10 | 604 s |
| folder kept whole | `web/dist` (clean), confirmed | 11 | 628 s |
| and checkouts reused | `web/dist` (clean), confirmed | 11 | 168 s |

1.1.0 named one file of the folder: it breaks the check on its own, but so
do the 18 others, and deleting it would not have fixed anything. The search
now checks the rest of a folder before narrowing it down. The run time came
from the checkouts, not from the command (0.1 s per run): from a shallow
repository, git copies a 395 MB pack into each checkout, and that read-only
pack prevented reuse, so every experiment made a new checkout (about 90 s).
No decoy was reported. Windows 11, Python 3.13.15, Node.js 24.19, 2026-12-14.

### A private project (anonymized)

A Node.js project of the author, run on 2026-12-13 with `node --test` on its
test files: 254 local candidates (8 ignored, 165 untracked, 81 modified paths,
including 5 Claude Code worktrees under `.claude/worktrees/`), 2 more withheld
as secrets, 2 large data folders excluded with `--exclude`. No cause was
found, and the result says why:

- With 40 test files, the command failed in the working tree itself (a
  package was not installed), so `baseline_failed` was correct.
- With the 15 files that pass in the working tree, it still failed in every
  checkout: the tests read a sibling repository (`../<other repository>`),
  which no clone of this one contains. CloneParity reported
  `baseline_failed` after 16 experiments (323 s), naming the links that point
  outside the repository among the possible reasons. Projects split across
  repositories that must sit side by side are outside what it can check.
- A stray file named `NUL` (left by `> NUL` run from a POSIX shell) was
  reported as a write outside the checkout. It is now reported as a Windows
  device name, and the home directory is also hidden in error messages that
  print paths with doubled backslashes; both were found in this run.

A second private project of the author, a web application whose inventory
script reads a neighbouring repository (`../<other repository>/src`), was run
on 2026-12-14 (Windows 11, Python 3.13) with that script as the command:

| Run | Result | Experiments | Time |
|---|---|---|---|
| No option | `baseline_failed` (the neighbour is missing in every checkout; the report suggests `--sibling`) | 2 | 30 min 39 s |
| `--exclude` on the two folders the new warning named | `baseline_failed`, same reason | 2 | 1 min 17 s |
| `--sibling <other repository>` | `parity` | 1 | 5 min 47 s |

Almost all of the first run was spent copying about 26 GB of ignored data and
report folders (about 270,000 files) into one checkout, without any message.
The report now names the slowest items when that copy takes over 60 s
("packs (1008 s), reports (645 s)" here) and suggests `--exclude`. With
`--sibling`, most of the time is the clone of the neighbour (27,521 files,
1.26 GiB); the command itself takes 2.2 s. The clone holds only the
neighbour's committed files: tests of this project that read its ignored
data still cannot be checked. Both repositories were unchanged after the runs
(same `git status --porcelain`).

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

Same scenarios on 2026-12-14, 1.1.0 against commit `db2ce8d`, two rounds run
one after the other: both report the same causes after the same number of
experiments in every scenario. Total time 63.7 s for 1.1.0 and 63.2 s for
`db2ce8d` (mean of two rounds), within the variation between rounds.

## 5. Test suite

`python -m unittest discover -s tests` (87 tests, 5 to 10 minutes) passes on
this machine (Windows 11) with Python 3.13.15 (87 tests, 472 s, 2026-12-14, commit `1e9bcc2`;
87 tests, 453 s, the same day, after the review fixes;
86 tests, 394 s, commit `65e3222`;
77 tests, 450 s, earlier the same day; 68 tests, 403 s, 2026-12-13,
for 1.1.0 before the last report test was added; 59 tests, 378 s, at 1.0.0);
the previous 57-test version also passed with Python 3.11.15, 3.12.13 and
3.14.7. Under WSL2 Ubuntu the suite takes under 40 s.

Where the time goes on Windows (a profiled run on 2026-12-14, 491 s with the
profiler): the test process itself starts about 13,900 git processes, not
counting those of the commands under test. One git call costs 18 ms on this
machine and 1.6 ms under WSL, so process creation alone accounts for about
250 s. The engine tests take 65% of the time; the slowest four (setup step,
persistent cache, state that must not leak, secrets) take 40 to 60 s each
because each runs several complete analyses.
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
- a repository reached through a link or a short name, whose files hold the
  path in that form;
- CLI exit codes, Markdown/JSON/HTML reports (HTML escaping), MCP protocol
  (cancellation, EOF, invalid arguments as `isError`, progress).

On 2026-12-14 (77 tests, 450 s, Python 3.13) the MCP server was also started
by three agent clients, each with an isolated configuration and no model
request: Claude Code 2.1.325 (`claude mcp list`: connected; `claude plugin
validate .`: passed, one warning for the missing plugin icon), Codex
(`codex mcp get`) and OpenCode (`opencode mcp list`: connected). A scripted
stdio client ran `verify` and `check` end to end on a synthetic repository.
Cursor was not tested.

## 6. Platforms: what is and is not demonstrated

| Platform | Status |
|---|---|
| Windows 11, Python 3.11-3.14 | Demonstrated on this machine: the test suite, the benchmark, the real cases and the MCP client test on this page. |
| Linux: WSL2 Ubuntu 26.04, Python 3.14.4 | Demonstrated: at commit `db2ce8d`, 87 tests pass (4 Windows-only tests skipped) in 35 s, 44 MB peak memory (86 tests in 45 s at `65e3222`; 59 tests in 38 s at 1.0.0); the benchmark passes 5 of 5 Python scenarios (Node, Rust, .NET and Java skipped: those toolchains are not installed in WSL); the pqcscan real case passes (6 experiments, 1.3 s). The other real cases were not run on Linux (missing toolchains). |
| GitHub Actions: Ubuntu, macOS, Windows | First run on 2026-12-13, commit `416bc71`. The Action job passed on the three systems. Tests passed on Ubuntu with Python 3.13. On macOS and Windows, with Python 3.9 and 3.13, one test failed, the same one on both: the runners reach their temporary folder through a link (`/var` -> `/private/var` on macOS) or an 8.3 short name (Windows), and the check for files holding the repository's absolute path compared only the resolved form. Fixed, with a regression test, in the next commit. Python 3.9 did not start on Ubuntu, because setup-python has no 3.9 build for Ubuntu 26.04; CI now runs 3.9 on `ubuntu-24.04`. Second run, commit `ec6d378`: 8 of 9 jobs passed (Action on the three systems; tests on Ubuntu 3.13 and 24.04 with 3.9, macOS 3.9 and 3.13, Windows 3.13). Windows with Python 3.9 failed one test: Ctrl+Break was handled only after the 60 s command ended (exit code 130, but after 58 s). Rather than skip that test, Python 3.9 (end of life since October 2025) was dropped: CloneParity now requires 3.10, and CI runs 3.10 and 3.14 on the three systems. Commits `08094ed` and `ea5813f`: all 9 jobs passed, no test skipped. The same failure then came back on Windows with Python 3.10 (commits `e83faa9` and `a2fd2ef`), so 3.9 was not the cause. Reproduced locally with Python 3.10.20 (4 failures in 6 runs): when the interruption was handled as a 0.25 s `Popen.wait(timeout)` step ended, Python 3.10 waited again for the child with the time left, which was negative, and Windows read it as a wait of about 49 days. CloneParity now polls the process instead; after the fix, 10 of 10 local runs took 5.4 to 5.5 s. Commit `f9abbb5` (run 49167141655): all 9 jobs passed, including Windows with Python 3.10. macOS is tested only in GitHub Actions, not on a physical Mac. On 2026-12-13 the history was rewritten to replace a personal email address in commit metadata; the runs above still showed it, so each commit was run again on its own branch: `416bc71` failed again in the same way (macOS and Windows, and Python 3.9 on Ubuntu; run 49172505216), `cd38d50` and `96258ee` failed again on Python 3.9 on Ubuntu, `a1a975e`, `08094ed` and `ea5813f` passed again, and `ec6d378` and `a2fd2ef`, which had each failed one Windows job, passed all 9 jobs (runs 49172503525 and 49172504501): that failure was intermittent, which matches the cause found later. |
| Python 3.10 | Full suite in CI on Ubuntu, macOS and Windows (run 49159648790). |

The matrix is defined in `.github/workflows/ci.yml`. Results of later runs
are on the repository's Actions page; this page records only runs that were
checked by hand.
