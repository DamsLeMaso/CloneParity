import unittest

from cloneparity.engine import UsageError
from cloneparity.proof import _check_case_collisions


class CaseCollisionTests(unittest.TestCase):
    def test_directory_aliases(self):
        for paths in (["Dir/a", "dir/b"], ["a/B/x", "a/b/y"], ["A", "a/b"]):
            with self.subTest(paths=paths), self.assertRaisesRegex(UsageError, "case-colliding"):
                _check_case_collisions(paths)

    def test_full_path_aliases(self):
        with self.assertRaises(UsageError):
            _check_case_collisions(["a.txt", "A.txt"])

    def test_distinct_paths_and_shared_prefix(self):
        _check_case_collisions(["Dir/a", "Dir/b", "Other/a"])
