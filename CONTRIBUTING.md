# Contributing

Thanks for helping. Bug reports with a reproducible case are the most useful
contribution; see the issue templates.

## Development setup

You need Python 3.9 or later and Git. There are no dependencies.

```bash
git clone https://github.com/DamsLeMaso/CloneParity
cd CloneParity
python -m unittest discover -s tests -v
python examples/demo.py
```

The tests create temporary Git repositories and run real analyses; the full
suite takes about a minute. Tests that need symbolic links or Windows
junctions skip themselves where these are not available.

## Guidelines

- Keep the runtime dependency-free and compatible with Python 3.9 (every module
  starts with `from __future__ import annotations`).
- Never write to the analyzed repository. Any new code path that copies or
  deletes files goes through `workspace.py`, which refuses links and paths
  outside the checkout.
- Report what was measured, not what is assumed: a cause is confirmed only by
  experiments, and suggestions are labelled as hints.
- Add a test that fails without your change. Behaviour that depends on the
  operating system needs a test on that system; CI runs Linux, macOS and
  Windows with Python 3.9 and 3.13.
- Update `CHANGELOG.md` and the documentation in `docs/` when behaviour or
  options change.

## Pull requests

Describe the problem, the change and how you verified it. Small, focused pull
requests are easier to review.
