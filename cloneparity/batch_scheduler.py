"""Bounded parallel scheduling; no acceptance or shared mutable checkout state."""
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from threading import Event


def run_waves(tasks, jobs, execute, stable, cancel=None):
    """Run waves of independent tasks; revalidate shared inputs between waves.

    Return only completed results in input order. Caller owns cleanup and
    must reject incomplete work. Cancellation is cooperative in execute.
    """
    if type(jobs) is not int or not 1 <= jobs <= 4:
        raise ValueError("jobs must be 1..4")
    cancel = cancel if cancel is not None else Event()
    results = []
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        try:
            for start in range(0, len(tasks), jobs):
                if cancel.is_set() or not stable():
                    return results, False
                futures = [pool.submit(execute, task, cancel) for task in tasks[start:start + jobs]]
                done, _ = wait(futures, return_when=FIRST_EXCEPTION)
                for future in done:
                    if future.exception() is not None:
                        cancel.set()
                        future.result()
                results.extend(future.result() for future in futures)
                if cancel.is_set() or not stable():
                    return results, False
        except BaseException:
            cancel.set()
            raise
    return results, True
