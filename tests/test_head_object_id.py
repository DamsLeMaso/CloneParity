import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, head_commit


class HeadObjectIdTests(unittest.TestCase):
    def test_valid_object_ids(self):
        for oid in ("a" * 40, "b" * 64):
            with self.subTest(oid=oid), patch("cloneparity.gitutil.git", return_value=oid + "\n"):
                self.assertEqual(head_commit(Path(".")), oid)

    def test_invalid_nonempty_output(self):
        for oid in ("warning", "g" * 40, "a" * 39, "a" * 40 + "\nextra"):
            with self.subTest(oid=oid), patch("cloneparity.gitutil.git", return_value=oid):
                with self.assertRaisesRegex(GitError, "invalid HEAD object ID"):
                    head_commit(Path("."))
