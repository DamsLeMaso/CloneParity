import unittest
from pathlib import Path
from cloneparity.gitutil import remove_tree


class CleanupAttemptsTests(unittest.TestCase):
    def test_nonpositive_attempts_rejected(self):
        for attempts in (0, -1):
            with self.subTest(attempts=attempts):
                with self.assertRaisesRegex(ValueError, "cleanup attempts must be positive"):
                    remove_tree(Path("unused"), attempts=attempts)
