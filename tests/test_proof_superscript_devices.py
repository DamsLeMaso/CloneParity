"""Windows device aliases must not enter portable proof snapshots."""
import unittest

from cloneparity.engine import UsageError
from cloneparity.proof import _relative


class SuperscriptDevicePathTests(unittest.TestCase):
    def test_reserved_aliases(self):
        for prefix in ("COM", "LPT", "com", "lpt"):
            for digit in "¹²³":
                for suffix in ("", ".txt"):
                    with self.subTest(prefix=prefix, digit=digit, suffix=suffix):
                        with self.assertRaises(UsageError):
                            _relative("nested/" + prefix + digit + suffix)

    def test_ordinary_unicode_names(self):
        self.assertEqual(_relative("nested/COM⁴.txt"), ["nested", "COM⁴.txt"])
        self.assertEqual(_relative("nested/note¹.txt"), ["nested", "note¹.txt"])
