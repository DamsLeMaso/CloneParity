import os
import subprocess
import sys
import time
import unittest

from cloneparity.resources import poll_with_rusage


@unittest.skipUnless(sys.platform.startswith("linux") or sys.platform == "darwin", "POSIX rusage")
class ResourceTests(unittest.TestCase):
    def test_wait4_reaps_once_and_measures_cpu_and_memory(self):
        proc = subprocess.Popen([sys.executable, "-c", "x=bytearray(16*1024*1024); sum(range(2000000))"])
        counters = {}
        deadline = time.monotonic() + 10
        try:
            while poll_with_rusage(proc, counters) is None:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.005)
            self.assertEqual(proc.wait(), 0)
            self.assertGreater(counters["cpu_seconds"], 0)
            self.assertGreaterEqual(counters["peak_memory_bytes"], 16 * 1024 * 1024)
            self.assertEqual(counters["memory_kind"], "max_resident_set")
            previous = dict(counters)
            self.assertEqual(poll_with_rusage(proc, counters), 0)
            self.assertEqual(counters, previous)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


if __name__ == "__main__":
    unittest.main()
