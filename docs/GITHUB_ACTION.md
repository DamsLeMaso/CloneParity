# GitHub Action

The action runs `cloneparity check` (or `verify`) on a runner, writes the Markdown report to
the job summary and uploads the JSON, Markdown and HTML reports as an artifact.
It needs Python 3.10+ on the runner (GitHub-hosted runners have it) and
installs nothing.

## When it helps in CI

A CI checkout is already fresh, so the action answers a narrower question than
on a laptop: **does the command still pass from a clean checkout, without what
the earlier steps of the job left behind?** It catches tests that only pass
because a previous step generated an ignored file, downloaded a fixture or
set an environment variable, and names those items.

```yaml
name: clone parity
on: [pull_request]

jobs:
  parity:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: make generate          # leaves ignored files behind
      - uses: DamsLeMaso/CloneParity@main
        with:
          setup: pip install -e .
          command: python -m pytest -q
```

`@main` follows the latest changes. To pin a version, use a release tag
(`@v2.2.0`) or, better, a commit SHA.

## Inputs

| Input | Default | Meaning |
|---|---|---|
| `command` | (required) | Command to check, run by the shell from the root of each checkout. |
| `mode` | `check` | `check`: find the exact local items a fresh checkout is missing. `verify`: fast gate, only says whether a fresh checkout passes (one or two runs). |
| `setup` | | Command run before it in every checkout, e.g. `npm ci`. |
| `working-directory` | `.` | Repository to analyze. |
| `args` | | Extra CLI options, split on spaces, e.g. `--timeout 300 --env API_URL`. |
| `python` | `python3` (`python` on Windows) | Interpreter to use. |
| `fail-on` | `broken` | `broken`: fail on broken, baseline failure, error or interruption. `inconclusive`: also on inconclusive results. `never`: report only. |
| `upload-report` | `true` | Upload the reports as an artifact. |
| `artifact-name` | `cloneparity-report` | Artifact name. |

## Outputs

| Output | Meaning |
|---|---|
| `status` | `parity`, `broken`, `inconclusive`, `baseline_failed`, `interrupted` or `error`. |
| `exit-code` | CloneParity's exit code. |
| `report-dir` | Directory with `cloneparity.json`, `cloneparity.md` and `cloneparity.html`. |

Example: report only, then act on the result.

```yaml
      - id: parity
        uses: DamsLeMaso/CloneParity@main
        with:
          command: npm test
          fail-on: never
      - if: steps.parity.outputs.status == 'broken'
        run: echo "Fresh-checkout dependencies found, see the job summary."
```

## Notes

- A shallow checkout (the `actions/checkout` default) is enough: only `HEAD`
  is checked out in experiments. CloneParity prints a warning about it, which
  can be ignored.
- The analysis runs the command many times. Set `--timeout` through `args`
  to bound the job's duration, and with `mode: check` also
  `--max-experiments` (`verify` runs the command at most twice and rejects
  that option).
- Reports never contain secret file contents; detected tokens and values of
  secret-named environment variables are redacted. Review your command's
  output before making artifacts public.
