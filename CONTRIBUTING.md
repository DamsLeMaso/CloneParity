# Contributing

Thanks for helping. Bug reports with a reproducible case are the most useful
contribution; see the issue templates.

## Development setup

You need Python 3.10 or later and Git. There are no dependencies.

```bash
git clone https://github.com/DamsLeMaso/CloneParity
cd CloneParity
python tests/parallel.py
python examples/demo.py
```

`tests/parallel.py` runs the same tests as `python -m unittest discover -s tests -v`,
one per worker process. Use `-k TEXT` for some of them and `-j N` to choose the
number of processes.

The tests create temporary Git repositories and run real analyses. One after the
other, they take under a minute on Linux and 5 to 10 minutes on Windows, where
process start-up and file creation are slower. Tests that need symbolic links or Windows
junctions skip themselves where these are not available.

## Guidelines

- Keep the runtime dependency-free and compatible with Python 3.10 (every module
  starts with `from __future__ import annotations`).
- Never write to the analyzed repository. Any new code path that copies or
  deletes files goes through `workspace.py`, which refuses links and paths
  outside the checkout.
- Report what was measured, not what is assumed: a cause is confirmed only by
  experiments, and suggestions are labelled as hints.
- Add a test that fails without your change. Behaviour that depends on the
  operating system needs a test on that system; CI runs Linux, macOS and
  Windows with Python 3.10 and 3.14.
- Update `CHANGELOG.md` and the documentation in `docs/` when behaviour or
  options change.

## Releasing

1. Set the version in `cloneparity/__init__.py`, `pyproject.toml` and
   `server.json` (a test checks that they agree), and date the
   `CHANGELOG.md` entry.
2. Publish a GitHub release tagged `vX.Y.Z`. The `Release` workflow builds
   the package, uploads it to PyPI through trusted publishing (no token:
   PyPI must list this repository, workflow `release.yml` and environment
   `pypi` as a trusted publisher), then publishes `server.json` to the MCP
   Registry with GitHub OIDC. The registry checks the
   `<!-- mcp-name: ... -->` line at the top of `README.md`.

## Pull requests

Describe the problem, the change and how you verified it. Small, focused pull
requests are easier to review.
