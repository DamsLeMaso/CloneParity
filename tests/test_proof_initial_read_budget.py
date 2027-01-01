"""Reject an oversized initial read even if the file shrinks again."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, mock_open
from cloneparity.proof import _file_info, UsageError


class InitialReadBudgetTests(unittest.TestCase):
    def test_initial_read_exceeds_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.txt"
            path.write_bytes(b"a")
            with patch.object(Path, "open", mock_open(read_data=b"ab")), \
                    patch("cloneparity.proof.os.fstat", return_value=path.lstat()), \
                    patch("cloneparity.proof.stat_change_ns",
                          side_effect=lambda st, **kw: st.st_ctime_ns):
                with self.assertRaisesRegex(UsageError, "byte limit"):
                    _file_info(path, "sample.txt", 1, check_secrets=False)
