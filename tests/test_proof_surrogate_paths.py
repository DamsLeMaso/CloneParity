import unittest

from cloneparity.engine import UsageError
from cloneparity.proof import _relative


class ProofSurrogatePathTests(unittest.TestCase):
    def test_surrogates_are_rejected(self):
        for value in ("bad\ud800.txt", "folder/bad\udcff"):
            with self.subTest(value=ascii(value)):
                with self.assertRaises(UsageError):
                    _relative(value)

    def test_valid_unicode_is_preserved(self):
        self.assertEqual(_relative("folder/é😀.txt"), ["folder", "é😀.txt"])
