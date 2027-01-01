"""Bound the amount read from a growing snapshot file."""
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.engine import UsageError
from cloneparity.proof import _file_info


class SnapshotReadBoundTests(unittest.TestCase):
    def test_growth_reads_only_one_byte_past_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.txt"
            path.write_bytes(b"abcd")
            stream = io.BytesIO(b"abcdefghij")
            stream.fileno = lambda: 0
            with patch.object(Path, "open", return_value=stream), \
                    patch("cloneparity.proof.MAX_SCAN_BYTES", 4), \
                    patch("cloneparity.proof.os.fstat", return_value=path.lstat()), \
                    patch("cloneparity.proof.stat_change_ns",
                          side_effect=lambda st, **kw: st.st_ctime_ns), \
                    patch.object(stream, "read", wraps=stream.read) as read:
                with self.assertRaisesRegex(UsageError, "byte limit"):
                    _file_info(path, "fixture.txt", 5, check_secrets=False)
                self.assertEqual([call.args[0] for call in read.call_args_list], [4, 2])

    def test_exact_budget_succeeds(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.txt"
            path.write_bytes(b"abcd")
            with patch("cloneparity.proof.MAX_SCAN_BYTES", 2):
                self.assertEqual(_file_info(path, "fixture.txt", 4, False)[0], 4)
