import unittest
from unittest.mock import patch

from cloneparity.engine import UsageError
from cloneparity.proof import _checked_index


class IndexDuplicateTests(unittest.TestCase):
    def test_duplicate_stage_zero_path_rejected(self):
        row = "H 100644 " + "a" * 40 + " 0\tfile.txt\0"
        with patch("cloneparity.proof.git", return_value=row + row):
            with self.assertRaisesRegex(UsageError, "duplicate paths"):
                _checked_index(None)

    def test_distinct_paths_preserve_digest_input(self):
        prefix = "H 100644 " + "a" * 40 + " 0\t"
        rows = [prefix + "a.txt", prefix + "b.txt"]
        with patch("cloneparity.proof.git", return_value="\0".join(rows) + "\0"):
            self.assertEqual(_checked_index(None), "\0".join(r[2:] for r in rows) + "\0")
