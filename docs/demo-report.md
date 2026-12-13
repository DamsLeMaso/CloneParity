# CloneParity: Fresh clone is broken

- **Repository:** `<tmp>/demo-project` at `67bd4a28c752`
- **Command:** `python -B run_tests.py`
- **Status:** `broken` (exit code 1), 16 experiments, 12.1 s
- **Environment:** CloneParity 1.1.0, Python 3.13.15, git version 2.55.0.windows.3, Windows-11, layout `clone`

A fresh checkout fails. Restoring 2 local item(s) makes it pass. Verified: the set passes on its own and every item is necessary.

## Required local items

| Kind | Item | Suggested fix |
|------|------|---------------|
| ignored | `fixtures/users.json` | Test data is ignored by a `.gitignore` rule: commit it, e.g. add `!fixtures/users.json` after the matching rule (check with `git check-ignore -v`). |
| untracked | `testutil.py` | Commit it (`git add testutil.py`) if it belongs to the project, or generate it in a setup step. |

- **Verification:** confirmed
- **Minimality:** 1-minimal: removing any single item makes the command fail. It is one sufficient set, not necessarily the smallest possible one.
- **Alternative sources:** none: the other candidates alone do not make it pass

## Fix it

Commit:

```sh
git add -f -- fixtures/users.json   # and un-ignore it in .gitignore
git add -- testutil.py
```


Suggested fixes are hints based on the item's kind and name, not verified diagnoses.

## Local state

- Candidates: 2 ignored, 1 untracked
- Withheld as secrets (never copied): 1
- Links pointing outside the repository (not copied): 0
- Unreadable: 0
- Excluded caches: 0

  - withheld `.env`: secret file name

## Experiments

| # | Experiment | Items | Result | Exit | Time (s) |
|---|------------|------:|--------|-----:|---------:|
| 1 | baseline: checkout + all local state | 3 | pass | 0 | 0.12 |
| 2 | fresh checkout, no local state | 0 | fail | 1 | 0.13 |
| 3 | reduce | 2 | fail | 1 | 0.12 |
| 4 | reduce | 1 | fail | 1 | 0.12 |
| 5 | reduce | 1 | fail | 1 | 0.12 |
| 6 | reduce | 1 | fail | 1 | 0.12 |
| 7 | reduce | 2 | pass | 0 | 0.12 |
| 8 | refine fixtures/ | 3 | fail | 1 | 0.12 |
| 9 | refine fixtures/ | 2 | pass | 0 | 0.12 |
| 10 | refine: only the folder fixtures | 2 | fail | 1 | 0.12 |
| 11 | verify: required set alone (run 1) | 2 | pass | 0 | 0.17 |
| 12 | verify: required set alone (run 2) | 2 | pass | 0 | 0.17 |
| 13 | verify: without ignored:fixtures/users.json | 1 | fail | 1 | 0.17 |
| 14 | verify: without untracked:testutil.py | 1 | fail | 1 | 0.12 |
| 15 | alternatives: everything except ignored:fixtures/users.json | 2 | fail | 1 | 0.12 |
| 16 | alternatives: everything except untracked:testutil.py | 3 | fail | 1 | 0.12 |
