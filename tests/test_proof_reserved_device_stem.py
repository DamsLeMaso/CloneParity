import unittest

from cloneparity.engine import UsageError
from cloneparity.proof import _relative


class ReservedDeviceStemTests(unittest.TestCase):
    def test_device_stem_with_spaces_is_rejected(self):
        for path in ("CON .txt", "dir/NUL  .log", "COM1 .dat", "LPT9 .txt"):
            with self.subTest(path=path), self.assertRaises(UsageError):
                _relative(path)

    def test_ordinary_stem_with_spaces_is_allowed(self):
        self.assertEqual(_relative("dir/notes .txt"), ["dir", "notes .txt"])
