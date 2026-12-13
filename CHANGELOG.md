# Changelog

## 1.0.0 - unreleased

Rewritten engine. Breaking changes from 0.1.0: the baseline no longer runs in
the working tree (use `--baseline-in-place`), and report fields changed.

- Candidates beyond ignored files: untracked files, modified and deleted
  tracked files, environment variables (`--env`, `--isolate-env`)
- The original repository is never written to: every experiment, including the
  baseline, runs in a checkout of a private bare copy; checkouts and cache
  must be outside the repository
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
- Symlinks and Windows junctions: recreated only inside the repository, never
  written through, and removed without following them
- Timeouts and Ctrl+C kill the whole process tree; `--setup` command;
  `--repeat` for flaky suites
- Self-contained HTML report
- MCP server (`cloneparity mcp`) for Codex, Claude Code and other clients
- Composite GitHub Action with job summary, outputs and report artifact
- Documentation: CLI, MCP, GitHub Action, validation on real repositories

## 0.1.0 - 2026-12-13

First release.

- `cloneparity check`: baseline, fresh clone, upper bound, ddmin reduction,
  hierarchical refinement of directories, reproducibility and necessity checks
- `cloneparity list`: candidates, protected secrets and excluded caches
- Secret protection, including files inside ignored directories
- JSON and Markdown reports, exit codes 0 to 4
- GitHub Actions on Linux, macOS and Windows
