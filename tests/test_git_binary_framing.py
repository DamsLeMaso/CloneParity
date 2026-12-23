"""Git machine-readable output must preserve carriage returns in paths."""
import subprocess
import unittest
from unittest.mock import patch

from cloneparity.gitutil import git


class GitBinaryFramingTests(unittest.TestCase):
    def test_preserves_carriage_returns_and_nul(self):
        raw = b"M\0file\rname\0A\0other\r\nname\0"
        with patch("cloneparity.gitutil.subprocess.run",
                   return_value=subprocess.CompletedProcess([], 0, raw, b"")) as run:
            self.assertEqual(git(["diff", "-z"], "."), raw.decode("utf-8"))
            self.assertFalse(run.call_args.kwargs.get("text", False))

    def test_stdin_preserves_exact_bytes(self):
        with patch("cloneparity.gitutil.subprocess.run",
                   return_value=subprocess.CompletedProcess([], 0, b"", b"")) as run:
            git(["check-ignore", "--stdin", "-z"], ".", input="file\r\nname\0")
            self.assertEqual(run.call_args.kwargs["input"], b"file\r\nname\0")
