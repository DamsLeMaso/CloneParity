import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.engine import UsageError
from cloneparity.proof import _checked_index


class IndexMetadataTests(unittest.TestCase):
    def test_invalid_metadata_is_rejected(self):
        oid = "a" * 40
        for row in (f"H 100644 {oid} 0", f"H 100644 {oid} 0\t",
                    f"H 100600 {oid} 0\tfile", "H 100644 bad 0\tfile"):
            with self.subTest(row=row), patch("cloneparity.proof.git", return_value=row + "\0"):
                with self.assertRaises(UsageError):
                    _checked_index(Path("."))

    def test_valid_metadata_preserves_digest_input(self):
        for length in (40, 64):
            for mode in ("100644", "100755", "120000"):
                row = f"{mode} {'a' * length} 0\tfile\0"
                with self.subTest(mode=mode, length=length), patch("cloneparity.proof.git", return_value="H " + row):
                    self.assertEqual(_checked_index(Path(".")), row)
