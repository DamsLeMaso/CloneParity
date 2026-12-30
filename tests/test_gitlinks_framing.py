"""Reject incomplete or malformed recursive tree listings."""
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, gitlinks


class GitlinksFramingTests(unittest.TestCase):
    def test_valid_listings(self):
        for oid in ("a" * 40, "b" * 64):
            for output, expected in (
                ("", set()),
                (f"100644 blob {oid}\tfile\0", set()),
                (f"160000 commit {oid}\tmodule\tname\0", {"module\tname"}),
            ):
                with self.subTest(output=output), patch("cloneparity.gitutil.git", return_value=output):
                    self.assertEqual(gitlinks(Path(".")), expected)

    def test_malformed_listings(self):
        oid = "a" * 40
        for output in (
            f"160000 commit {oid}\tmodule",
            f"100644 blob {oid}\tfile\0\0",
            f"160000 blob {oid}\tmodule\0",
            f"160000 commit {oid}\0",
            "100644 blob invalid\tfile\0",
            f"100644 blob {oid}\t\0",
        ):
            with self.subTest(output=output), patch("cloneparity.gitutil.git", return_value=output):
                with self.assertRaises(GitError):
                    gitlinks(Path("."))
