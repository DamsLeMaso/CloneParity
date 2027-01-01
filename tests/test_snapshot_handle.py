"""Snapshot reads must verify the opened file, not just its pathname."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.engine import UsageError
from cloneparity.proof import _file_info


class SnapshotHandleTests(unittest.TestCase):
    def test_normal_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.txt"
            path.write_bytes(b"abc")
            size, digest, _ = _file_info(path, path.name, 3, False)
            self.assertEqual(size, 3)
            self.assertEqual(digest, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")

    @unittest.skipIf(os.name == "nt", "POSIX handle identity comparison")
    def test_different_open_handle_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.txt"
            other = Path(directory) / "other.txt"
            path.write_bytes(b"abc")
            other.write_bytes(b"xyz")
            stamp = path.stat()
            os.utime(other, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            with other.open("rb") as stream:
                with patch.object(Path, "open", return_value=stream):
                    with self.assertRaisesRegex(UsageError, "changed while being captured"):
                        _file_info(path, path.name, 3, False)
