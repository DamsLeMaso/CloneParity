"""Run the test suite in several processes: ``python tests/parallel.py [-j N] [-k TEXT] [-v]``.

The same tests as ``python -m unittest discover -s tests``, one at a time in each
worker process. Most of the time goes to starting Git and Python, which leaves the
processor idle, above all on Windows. The exit code is 0 only when every
discovered test was run and none failed.
"""

from __future__ import annotations

import argparse
import multiprocessing
import os
import sys
import time
import unittest
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

TESTS = Path(__file__).resolve().parent
# These compare a duration with a limit of a few seconds: they run alone, after the others.
ALONE = ("test_commit_delta_guard.",)


def _prepare() -> None:
    for path in (str(TESTS), str(TESTS.parent)):
        if path not in sys.path:
            sys.path.insert(0, path)


def run_one(test_id: str) -> dict:
    """Run one test in this process and return what happened, as plain data."""
    start = time.perf_counter()
    suite = unittest.defaultTestLoader.loadTestsFromName(test_id)
    result = unittest.TestResult()
    result.buffer = True
    suite.run(result)
    problems = [("ERROR", str(test), text) for test, text in result.errors]
    problems += [("FAIL", str(test), text) for test, text in result.failures]
    problems += [("UNEXPECTED SUCCESS", str(test), "") for test in result.unexpectedSuccesses]
    return {
        "id": test_id, "run": result.testsRun, "problems": problems,
        "skipped": [reason for _, reason in result.skipped],
        "seconds": time.perf_counter() - start,
    }


def discover(text: str = "") -> list[str]:
    _prepare()
    loader = unittest.TestLoader()
    suite = loader.discover(str(TESTS))
    if loader.errors:
        raise SystemExit("\n".join(loader.errors))
    ids, stack = [], [suite]
    while stack:
        item = stack.pop()
        if isinstance(item, unittest.TestSuite):
            stack.extend(item)
        else:
            ids.append(item.id())
    repeated = [name for name, count in Counter(ids).items() if count > 1]
    if repeated:
        raise SystemExit(f"tests with the same name: {', '.join(repeated)}")
    return sorted(name for name in ids if text in name)


def run(ids: list[str], jobs: int, report) -> None:
    if not ids:
        return
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(jobs, mp_context=context, initializer=_prepare) as pool:
        futures = {pool.submit(run_one, name): name for name in ids}
        for future in as_completed(futures):
            name = futures[future]
            try:
                report(future.result())
            except Exception as error:  # a worker that died takes the waiting tests with it
                report({"id": name, "run": 0, "skipped": [], "seconds": 0.0,
                        "problems": [("NOT RUN", name, f"{type(error).__name__}: {error}\n")]})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the test suite in several processes.")
    parser.add_argument("-j", "--jobs", type=int, default=min(16, os.cpu_count() or 1),
                        help="worker processes (default: one per processor, at most 16)")
    parser.add_argument("-k", metavar="TEXT", default="", help="only the tests whose name contains TEXT")
    parser.add_argument("-v", "--verbose", action="store_true", help="print each test and its duration")
    args = parser.parse_args(argv)
    if args.jobs < 1:
        parser.error("--jobs must be at least 1")
    ids = discover(args.k)
    if not ids:
        print("no test found", file=sys.stderr)
        return 1
    start = time.perf_counter()
    done: list[dict] = []

    def report(item: dict) -> None:
        done.append(item)
        for kind, test, text in item["problems"]:
            print(f"{'=' * 70}\n{kind}: {test}\n{'-' * 70}\n{text}", flush=True)
        if args.verbose:
            state = item["problems"][0][0] if item["problems"] else "skipped" if item["skipped"] else "ok"
            print(f"{item['seconds']:7.1f}s {state} {item['id']}", flush=True)

    alone = [name for name in ids if name.startswith(ALONE)]
    run([name for name in ids if name not in alone], args.jobs, report)
    run(alone, 1, report)

    # Some Python versions leave tests skipped by a decorator out of testsRun.
    ran = sum(1 for item in done if item["run"] or item["skipped"])
    failed = sum(1 for item in done if item["problems"])
    skipped = sum(len(item["skipped"]) for item in done)
    print(f"Ran {ran} of {len(ids)} tests in {time.perf_counter() - start:.1f}s with {args.jobs} processes: "
          f"{failed} failed, {skipped} skipped")
    return 1 if failed or ran != len(ids) else 0


if __name__ == "__main__":
    raise SystemExit(main())
