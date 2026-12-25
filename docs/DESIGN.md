# Design, safety and limitations

This reference preserves the detailed behavior and trade-offs behind the [quick start](https://github.com/DamsLeMaso/CloneParity/blob/main/README.md).

## How it works

1. **Snapshot.** List what a fresh clone of `HEAD` lacks: ignored and untracked
   paths (empty folders included), modified and deleted tracked files, and, on
   request, environment variables. A fully ignored directory is one candidate.
   Common tool caches and editor folders (`__pycache__`, `.pytest_cache`,
   `.mypy_cache`, `.tox`, `.idea`, `.vscode`...) are excluded, and
   secret-looking files are withheld.
2. **Baseline.** Run the command in a private checkout with *all* that local
   state restored. Your working tree is only read.
3. **Fresh checkout.** Run it with no local state. If it passes: parity.
4. **Reduction.** The items that the failing output names are restored first,
   one error after the other. If they pass together, only they are reduced;
   otherwise the whole list is. The output only chooses what to try: every
   cause is still tested. A binary search per needed
   item, completed by *ddmin* (Zeller's delta debugging) when items interact,
   finds a passing subset
   from which no single item can be removed. Required directories are then
   narrowed down to the files inside them that matter, except installed
   dependencies (`node_modules`, `.venv`...), which are reported whole. For an output folder,
   the folder alone is tried in place of its stale content.
5. **Verification.** Run the set alone again (`--verify-runs`), then once
   without each of its items. The result is *confirmed* only if every run
   agrees. A flaky or order-dependent command gives an *unconfirmed* result,
   to be treated as a hypothesis.
6. **Alternatives.** It checks whether each required item could be swapped
   for other local items (an OR dependency, reported as `replaceable`).

The set found is **1-minimal**: every item in it is necessary. It is one
sufficient set, not necessarily the smallest possible one, and the report
says so. Fix categories are hints derived from each item's kind, name and
contents; the analysis proves that the items are needed, not that the fix is
right.

Each experiment runs in a checkout made from a private bare copy of the
repository. That copy is an independent clone, or a linked worktree with
`--layout worktree`. When it is safe, a checkout is reset and reused between
experiments: on Django this cut a 24-experiment analysis from 240 s to
42-57 s. With `--cache-dir`, results are cached across runs. Files are keyed
by content, and the cache also covers the toolchain on `PATH`.

## Safety

- **CloneParity does not modify your repository.** The baseline runs in a
  copy; the working tree, index, refs, configuration and hooks of your
  repository are only read. Checkouts, the cache and the temporary directory
  must live outside the repository. The test suite checks that a repository
  is byte-for-byte unchanged after an analysis. The exceptions are opt-in:
  `--baseline-in-place`, `--write-worktreeinclude` (only for a confirmed
  result), and report files (`--json`...) at a path you choose. The private
  copy has no remote, so a `git push` run by your command cannot reach your
  repository. Your command itself is not confined: see below.
- **Checkout reuse.** A checkout is reset (`git clean -ffdx`, `git reset --hard`)
  and reused only if the run left no link, junction or read-only entry in it,
  nothing in a submodule path, and the same HEAD, branch, refs, configuration,
  hooks, shallow boundary and index flags. Otherwise it is deleted. If the
  command changed state shared with the private copy (a push, or refs of a
  linked worktree), that copy is rebuilt. Tools that cache by absolute path
  outside the repository see the same path in successive experiments; use
  `--fresh-checkouts` if that matters.
- **Folders kept between runs.** A folder of 50 entries or more that is copied
  whole (`node_modules`) is moved out of the checkout after each run instead of
  being deleted. The type, mode, date, link target and content of every entry are
  compared with those recorded right after the copy: additions are removed,
  and changed or missing entries are copied again from the original. If the
  result is not the recorded state, the folder is discarded. Extended metadata
  (access rules, named streams) is not compared; `--fresh-checkouts` copies
  everything each time.
- **Links.** Only relative symlinks that stay inside the repository are
  recreated. Absolute symlinks and Windows junctions are reported, not
  copied; `--allow-external-links` recreates symlinks, never junctions.
  CloneParity never writes through a link, and a checkout that the command
  filled with links is deleted rather than reused. The `.git` file of a
  worktree nested in the repository (for example under `.claude/worktrees/`)
  points back to your repository's Git data, so it is treated the same way:
  reported, not copied.
- **Secrets.** Secret-looking files are withheld, not copied:
  - by name: `.env`, `*.pem`, `id_rsa`, `.npmrc`, `credentials.json`,
    `*.tfvars` and similar (`*.example`, `*.sample`, `*.template` are allowed);
    inside installed packages (`node_modules`, `site-packages`), files such as
    `cacert.pem` or `secrets.js` are part of the package: they are withheld
    only if their content looks secret;
  - by content: a private key, a cloud or API token, credentials in a URL, or
    a `password = ...` assignment with a value of 12 characters or more.

  Content detection is a heuristic: it reads the first 512 KiB of text files,
  skips binary files and the contents of dependency folders (`node_modules`,
  `.venv`...), and misses short or unusual passwords. `--allow-secret`,
  `--allow-secrets` and `--no-content-scan` turn it down or off.

  Environment variables appear in reports by name only. The values of
  variables named like `*TOKEN*`, `*SECRET*` or `*PASSWORD*`, and any detected
  token, are redacted from command output. Your home directory is shown as
  `~`. Use `--allow-secret GLOB` for a fixture that only looks like a secret.
- **Processes.** Each run has a timeout (`--timeout`). On timeout, Ctrl+C or
  an MCP cancellation, the command's process tree is killed: on POSIX its
  session, on Windows its job object, which also holds processes that
  detached from their parent. A process that deliberately leaves the session
  (`setsid`) or breaks away from the job is not tracked.
  Temporary checkouts are then deleted.

**What is not isolated.** CloneParity is not a sandbox. Your command runs as
you, with your network access, your home directory, your installed tools and
any absolute path it chooses to use. A command that writes to `~/.cache` or
to an absolute path in your repository can still do so. Review commands as
you would before running them yourself, and use a container or a CI runner
for untrusted code. Reports contain the last lines of each run's output, with
detected secrets redacted. Review a report before sharing it if your command
prints sensitive data (`--no-output` leaves output out).

## Limitations

- Dependencies outside the repository (global tools, files in your home
  directory, services) are out of scope, except environment variables and
  the `PATH` diagnostics above. A build that reads a neighbouring repository
  (`../shared-lib`) can get a clean copy of its `HEAD` with
  `--sibling shared-lib`; when a fresh checkout fails and the output mentions
  such a path, the report suggests it.
- Large untracked directories such as `.venv` or `node_modules` are candidates
  and are copied as a whole. Exclude them (`--exclude .venv`) and install
  dependencies with `--setup` instead when that is how your project builds.
- Submodule contents are not restored.
- When the tree both lacks a needed item and holds a breaking one, the
  search first looks for a passing configuration by leaving out a half, a
  quarter, then an eighth of the local items (at most 14 runs). If the
  breaking items are spread across all of these parts, it gives up: remove
  the suspect with `--exclude` and run again.
- Each experiment runs your command once (`--repeat` to run it more). The
  analyses in [docs/VALIDATION.md](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/VALIDATION.md) took 5 to 24
  experiments; plan for a multiple of your command's duration. `verify`
  needs one or two runs.
- Tested on Windows 11 (full suite with Python 3.13; earlier versions also
  with 3.11, 3.12 and 3.14), Linux (WSL2 Ubuntu, Python 3.14), and in GitHub
  Actions on Ubuntu, macOS and Windows with Python 3.10 and 3.14. Details:
  [docs/VALIDATION.md](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/VALIDATION.md).

## Related tools

CloneParity finds out what a fresh checkout needs. Other tools do neighbouring
jobs, often better:

- **Copying local files into new worktrees**: the `.worktreeinclude` file of
  Claude Code, the Codex app and Conductor, and tools such as
  [worktrunk](https://github.com/max-sixty/worktrunk) or
  [git-worktreeinclude](https://github.com/satococoa/git-worktreeinclude).
  They copy what the file declares; CloneParity can write that file from
  evidence (`--write-worktreeinclude`).
- **Reproducing the CI environment**: [act](https://github.com/nektos/act)
  runs GitHub Actions workflows in containers. CloneParity runs on your
  machine and is not a sandbox: it isolates the repository state, not the
  operating system or toolchain.
- **Seeing every file a build reads**, including outside the repository: a
  file-access tracer such as [fsatrace](https://github.com/jacereda/fsatrace),
  or Bazel's sandbox. One traced run lists the reads; CloneParity needs
  several runs but tells which items are actually required.
- **Python sdists missing files**: [check-sdist](https://github.com/henryiii/check-sdist)
  and [check-manifest](https://github.com/mgedmin/check-manifest).
- **Reducing a failing input**: [C-Reduce](https://github.com/csmith-project/creduce)
  or [Picire](https://github.com/renatahodovan/picire) shrink file contents
  with the same delta-debugging idea CloneParity applies to local items.

## Diagnostic examples

| Local state | Example | Fix category |
|---|---|---|
| Ignored file | a fixture caught by `*.json`, a `config.local.json` | `copy` (`.worktreeinclude`) or `commit` |
| File ignored only on Windows/macOS | `api/data/` also hides `api/Data/` (case-insensitive matching) | `commit`, flagged |
| Untracked file | a module you never `git add`-ed | `commit` |
| Local edit or deletion | a fix tested but not committed | `commit` |
| Generated output | `dist/`, `build/`, codegen | `build` |
| Dependencies | `node_modules/`, `.venv/` | `install` |
| Empty or output folder | a script writes into an ignored `.tmp/` | `mkdir` |
| Environment variable | `API_URL` exported in your shell profile | `env` |

It also works the other way round. When your tree fails but a fresh clone
passes, `check` names the local items that **break** the command (status
`baseline_failed`, causes with `"effect": "breaks"`): a leftover test from an
abandoned session, stale build output, a nested checkout picked up by the
test runner, a local edit, a variable. The fix is then a cleanup
(`git clean`, `git restore`, `unset`), suggested as a hint.

```
BASELINE_FAILED (confirmed): A fresh checkout passes, but your local state breaks the command: 1 local item(s) make it fail. Verified: the set breaks it on its own and every item is necessary.
breaking:
  untracked tests/test_wip_tls.py [fix: clean]
```

When both happen at once (the command needs an uncommitted config file and
fails on a stale build file, so the full tree and a fresh clone both fail),
`check` reports the two sets, each verified:

```
BASELINE_FAILED (confirmed): A fresh checkout fails, and so does one with all local state: restoring 1 local item(s) makes it pass, and 1 other local item(s) break it. Verified: both sets hold on repeated runs and every item is necessary.
required:
  untracked app.cfg [fix: commit]
breaking:
  ignored build/stale.out [fix: clean]
```

It also warns about things that would still break after copying:

- a required file that contains this checkout's absolute path;
- an environment variable that points into the repository;
- Git variables (`GIT_DIR`...) leaking from a hook;
- tools on `PATH` that come from different installations (`javac` from JDK 21,
  `java` from an older Java), when the command fails even with all local state.

## Detailed validation examples

- **8 real bugs, replayed at the commit before their fix.** Each comes from
  a public repository, at the parent of a "forgot to commit a file" fix, in
  Python, Rust, C#, TypeScript and JavaScript. Some examples:
  - [ferrite](https://github.com/FerriteFW/ferrite/pull/601): `include_bytes!`
    of a `.bin` file caught by a `*.bin` rule;
  - [aider](https://github.com/Aider-AI/aider/commit/0d4b6b6885efde93635644a37613643050e9fcfc):
    three new modules never added;
  - [gpx-utility-analyzer](https://github.com/jchable/gpx-utility-analyzer/pull/9):
    a source folder `Data/` hidden by the rule `api/data/` only because
    Windows matches ignore rules case-insensitively (flagged as such);
  - [swarmcraft](https://github.com/mafk21/swarmcraft/pull/6): an empty
    ignored `.tmp/` folder (fix: `mkdir`, not a copy of the stale file).

  All 8 passed: CloneParity reported the file or folder that the fix
  provided, and nothing else. The 7 scripted cases also add decoys (an
  untracked note, an untracked folder, an uncommitted README edit) that
  CloneParity must test and leave out. Four more cases are scripted in
  [benchmarks/cases.py](https://github.com/DamsLeMaso/CloneParity/blob/main/benchmarks/cases.py) but have not been run yet.
  Commit SHAs and reproduction steps are in
  [docs/VALIDATION.md](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/VALIDATION.md).
- **Two more, run by hand, each exposing a flaw in 1.1.0 that is now fixed.**
  [dividedworld#1149](https://github.com/keithpickering/dividedworld/issues/1149):
  an ignored `web/dist` breaks a license check; 1.1.0 named one file of the
  folder instead of the folder.
  [tktkscraper](https://github.com/d3v-shailu/tktkscraper/commit/6477af089):
  a `tests` rule hid the whole test suite; 1.1.0 suggested `.worktreeinclude`
  instead of the rule to remove.
- **Multi-language benchmark.** [benchmarks/run.py](https://github.com/DamsLeMaso/CloneParity/blob/main/benchmarks/run.py)
  builds ten scenarios with real toolchains: Python, Node.js, Rust
  (`include_str!`), .NET and Java. Each scenario has one known hidden
  dependency, and the run checks that exactly that one is reported. It passed
  10/10 on Windows; see [docs/VALIDATION.md](https://github.com/DamsLeMaso/CloneParity/blob/main/docs/VALIDATION.md).
- **Django-sized repository**, timings, and the test suite: same page.
