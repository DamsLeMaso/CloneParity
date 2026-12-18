"""Replacement objects must not silently change the source tree."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from cloneparity.engine import UsageError
from cloneparity.proof import _capture


class ReplacementRefsTest(unittest.TestCase):
    def test_replaced_head_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", tmp, *args], stderr=subprocess.STDOUT
                ).decode().strip()

            git("init", "-q")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            (root / "file.txt").write_text("first", encoding="utf-8")
            git("add", "file.txt")
            git("commit", "-qm", "first")
            first = git("rev-parse", "HEAD")
            (root / "file.txt").write_text("second", encoding="utf-8")
            git("commit", "-qam", "second")
            second = git("rev-parse", "HEAD")
            self.assertEqual(_capture(root, 1024).head, second)
            git("replace", second, first)
            with self.assertRaisesRegex(UsageError, "replacement refs"):
                _capture(root, 1024)
            git("replace", "-d", second)
            self.assertEqual(_capture(root, 1024).head, second)
