# CloneParity report: Fresh clone is broken

- **Repository:** `<tmp>/demo-project`
- **Commit:** `2453ae80e92db4431d6639e3961b1c7f3266e998`
- **Command:** `python run_tests.py`
- **Status:** `broken` (exit code 1)
- **Experiments:** 11
- **CloneParity:** 0.1.0

A fresh clone fails. 2 ignored path(s) are required to make it pass; result confirmed.

## Required ignored paths

- `local/a.txt`
- `local/b.txt`

Verification: **confirmed**.

Each of these paths exists only in your working tree. Commit it, generate it in a setup step, or document it (for example with a `.example` template).

## Candidates

- Tested ignored paths: 1
- Protected secrets (never copied): 0
- Excluded caches: 0

## Experiments

| # | Experiment | Files | Result | Exit | Time (s) |
|---|------------|------:|--------|-----:|---------:|
| 1 | baseline (original working tree) | 0 | pass | 0 | 0.07 |
| 2 | fresh clone, no ignored files | 0 | fail | 1 | 0.05 |
| 3 | fresh clone + all ignored candidates | 1 | pass | 0 | 0.05 |
| 4 | refine directory | 3 | pass | 0 | 0.06 |
| 5 | refine directory | 2 | pass | 0 | 0.06 |
| 6 | refine directory | 1 | fail | 1 | 0.05 |
| 7 | refine directory | 1 | fail | 1 | 0.05 |
| 8 | verify minimal set (run 1) | 2 | pass | 0 | 0.06 |
| 9 | verify minimal set (run 2) | 2 | pass | 0 | 0.05 |
| 10 | verify necessity of local/a.txt | 1 | fail | 1 | 0.05 |
| 11 | verify necessity of local/b.txt | 1 | fail | 1 | 0.08 |
