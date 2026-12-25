# Experimental advanced workflows

These are candidate features, not a released product or a sandbox.
Use trusted repositories, commands and patches only. No AI API is needed.
Nothing installs global hooks, changes permissions, applies a patch to the
source, commits, pushes or automatically launches another agent.

## Guardian: Claude Code and Codex

Experimental: tested offline only, not yet in a live Claude Code or Codex session.

Install this candidate into the same environment as the agent, confirm
`cloneparity --version` and initialize an explicit test contract:

    cloneparity init --dry-run -- python -m unittest discover
    cloneparity init -- python -m unittest discover
    cloneparity guardian

On a project with no existing agent settings file, you can explicitly create
one after reviewing the preview:

    cloneparity guardian --install --target claude
    cloneparity guardian --install --target codex

Each command creates only its selected project-local settings file. Running
it again with identical content is harmless. Different existing settings
are refused, not overwritten, and hook trust remains a separate user action.
Inspect the existing configuration and the generated JSON fragment.
Merge only the reviewed Stop entry into your existing
`.claude/settings.local.json` or `.codex/hooks.json`. Do not replace unrelated
settings. Review and trust the hook in the agent; verify the executable is
on its PATH. Remove the entry to disable it. The preview itself writes
nothing. Do not copy the fragment to a different worktree without
regenerating it: it pins the absolute repository root, normalized
configuration and timeout. Changing cloneparity.json requires renewed review.
The hook runs at every Stop in that project, including non-coding turns.
For slow or exploratory sessions, prefer manual prove until the integration
has been tested. Stop hooks are advisory lifecycle mechanisms, not security
enforcement; host timeout/errors or other hooks can affect continuation.

The hook reads only the event type, cwd and continuation flag, not transcript
content or commands from the event. On failure it requests continuation once;
when stop_hook_active is true it emits a warning rather than looping.
A pass identifies the exact captured working snapshot and requires successful
cleanup. It does not certify future commits, coverage or host isolation.
No result cache is used.

Runtime references:
- https://code.claude.com/docs/en/hooks
- https://learn.chatgpt.com/docs/hooks

Offline validation (no model, account or quota required):

    python -m unittest discover -s tests -p test_advanced.py -v

This includes real subprocess JSON I/O against simulated Stop events.
It does not establish that a real agent loads the hook or continues a turn.

End-to-end acceptance: enable on a disposable project with a passing and a
failing test, observe the actual Stop hook, confirm changed contract is refused,
then remove the hook. Tests of the JSON adapter do not prove real-client
integration. Record client versions and output separately.

## Verified patch handoff

For a reviewed patch generated against the current exact HEAD:

    cloneparity verify-patch --patch /path/fix.patch --base FULL_HEAD --plan
    cloneparity verify-patch --patch /path/fix.patch --base FULL_HEAD --expect-patch SHA256 -- python -m unittest discover

Replace FULL_HEAD and SHA256 with the values reviewed in the preview.
The patch is limited to 8 MiB, applied to a private checkout with Git's
normal path/index checks, then tested with the same explicit command in
independent candidate and baseline checkouts. Default two runs per group.
Only consistent candidate passes and baseline failures count as verified
improvement. Source changes and cleanup errors invalidate acceptance.
A patch that changes tests may produce misleading evidence; review changes
and coverage independently. No automatic application to the source is implemented.

### Automatic repair for a confirmed missing file

After diagnosis, review the exact missing file(s) and whether committing
them is appropriate. The first automatic repair strategy generates a Git
patch containing only those explicitly selected regular files absent from
HEAD (including ignored files). No model or arbitrary code synthesis.

    cloneparity repair-missing --base FULL_HEAD --path relative/file --plan
    cloneparity repair-missing --base FULL_HEAD --path relative/file --expect-selection SHA256 --output /outside/source/fix.patch -- python -m unittest discover

Review the selection fingerprint from the preview. The tool copies the
selected files privately, generates a binary-safe patch, replays that exact
patch against HEAD and tests it through the verified patch workflow.
Only a demonstrated improvement, unchanged source/selected bytes and
successful cleanup produce the new patch file. Existing output is never
overwritten. Review the patch; nothing stages or commits the real source.
Maximum 16 files, 8 MiB total selected bytes and 8 MiB patch. Secret-like
files and unsupported paths are rejected; secret scanning is heuristic.
This does not fix arbitrary logic defects or replace agent review.

## Agent Battle

Create two worktrees yourself at the same exact committed HEAD and let
the agents make independent uncommitted changes. Review both changes.
Then:

    cloneparity battle --left /path/claude --right /path/codex --plan
    cloneparity battle --left /path/claude --right /path/codex -- python -m unittest discover

The command refuses different bases and runs the same explicit test
contract on both captured snapshots, sequentially (two runs each by
default). A single winner means only that one candidate passed and the
other consistently failed this test. Both passing is a tie, both failing
is not a winner, and unavailable or mixed results are inconclusive.
It does not launch agents, rank models, merge their changes or measure
general code quality. Review test changes, performance and architecture
separately. Tests and all source snapshots remain local.
