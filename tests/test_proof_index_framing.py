"""Index listings must be completely NUL framed before proof trusts them."""
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.engine import UsageError
from cloneparity.proof import _checked_index


class IndexFramingTests(unittest.TestCase):
    def test_valid_and_empty_index(self):
        entry = "100644 " + "a" * 40 + " 0\tfile.txt"
        for raw, expected in [("", ""), ("H " + entry + "\0", entry + "\0")]:
            with self.subTest(raw=raw), patch("cloneparity.proof.git", return_value=raw):
                self.assertEqual(_checked_index(Path(".")), expected)

    def test_incomplete_or_empty_record_is_rejected(self):
        row = "H 100644 " + "a" * 40 + " 0\tfile.txt"
        for raw in [row, "\0", row + "\0\0", "\0" + row + "\0"]:
            with self.subTest(raw=raw), patch("cloneparity.proof.git", return_value=raw):
                with self.assertRaises(UsageError):
                    _checked_index(Path("."))
