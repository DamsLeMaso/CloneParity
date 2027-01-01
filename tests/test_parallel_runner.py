"""``tests/parallel.py`` must never report success for a test that failed or did not run."""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import parallel

SAMPLE = '''from __future__ import annotations
import os, unittest

class Sample(unittest.TestCase):
    def test_ok(self): pass
    @unittest.skip("not here")
    def test_skipped(self): pass
    def test_fails(self): self.fail("expected failure text")
    def test_subtests(self):
        for value in (1, 2):
            with self.subTest(value=value): self.assertEqual(value, 1)
    def test_worker_dies(self): os._exit(0)
'''


class ParallelRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="cloneparity-runner-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        (self.root / "tests").mkdir()
        shutil.copy(parallel.__file__, self.root / "tests" / "parallel.py")
        (self.root / "tests" / "test_sample.py").write_text(SAMPLE, encoding="utf-8")

    def run_sample(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(self.root / "tests" / "parallel.py"), "-j", "2", *args],
                              cwd=self.root, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=120)

    def test_success_and_skip(self):
        for name, summary in (("test_ok", "0 failed, 0 skipped"), ("test_skipped", "0 failed, 1 skipped")):
            done = self.run_sample("-k", name)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("Ran 1 of 1 tests", done.stdout)
            self.assertIn(summary, done.stdout)

    def test_failures_are_reported(self):
        for name, text in (("test_fails", "expected failure text"), ("test_subtests", "value=2")):
            done = self.run_sample("-k", name)
            self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
            self.assertIn(text, done.stdout)
            self.assertIn("1 failed", done.stdout)

    def test_dead_worker_and_broken_module_are_failures(self):
        done = self.run_sample("-k", "test_worker_dies")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("NOT RUN", done.stdout)
        self.assertIn("Ran 0 of 1 tests", done.stdout)
        (self.root / "tests" / "test_broken.py").write_text("import module_that_does_not_exist\n", encoding="utf-8")
        done = self.run_sample("-k", "test_ok")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("module_that_does_not_exist", done.stderr)

    def test_no_match_is_an_error(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(parallel.main(["-k", "no test has this name"]), 1)


if __name__ == "__main__":
    unittest.main()
