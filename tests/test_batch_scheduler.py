import threading
import time
import unittest
from cloneparity.batch_scheduler import run_waves


class SchedulerTests(unittest.TestCase):
    def test_bounded_parallelism_and_order(self):
        barrier = threading.Barrier(3)
        lock = threading.Lock()
        active = peak = 0
        def work(n, cancel):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            barrier.wait(timeout=3)
            with lock:
                active -= 1
            return n * 2
        result, stable = run_waves(list(range(9)), 3, work, lambda: True)
        self.assertEqual(result, list(range(0, 18, 2)))
        self.assertTrue(stable)
        self.assertEqual(peak, 3)

    def test_stale_wave_never_starts_remaining_tasks(self):
        calls = []
        checks = iter([True, False])
        result, stable = run_waves([1, 2, 3], 2, lambda n, _: n, lambda: next(checks))
        self.assertEqual(result, [1, 2])
        self.assertFalse(stable)
        result, stable = run_waves([1, 2], 2, lambda n, _: calls.append(n), lambda: False)
        self.assertEqual((result, stable, calls), ([], False, []))

    def test_exception_cancels_other_worker(self):
        barrier = threading.Barrier(2)
        stopped = threading.Event()
        def work(n, cancel):
            barrier.wait(timeout=3)
            if n == 1:
                raise RuntimeError('fixture')
            if cancel.wait(timeout=3):
                stopped.set()
        with self.assertRaises(RuntimeError):
            run_waves([0, 1], 2, work, lambda: True)
        self.assertTrue(stopped.is_set())

    def test_cancelled_and_invalid_budget(self):
        cancel = threading.Event()
        cancel.set()
        self.assertEqual(run_waves([1], 1, lambda *_: self.fail(), lambda: True, cancel), ([], False))
        for jobs in (0, 5, True):
            with self.assertRaises(ValueError):
                run_waves([], jobs, lambda *_: None, lambda: True)
