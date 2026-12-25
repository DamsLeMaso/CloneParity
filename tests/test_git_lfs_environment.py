"""Git inspection and checkout must not enable inherited LFS smudging."""
import os
import unittest
from unittest.mock import patch

from cloneparity.gitutil import _env


class GitEnvironmentTests(unittest.TestCase):
    def test_inherited_lfs_smudge_cannot_enable_downloads(self):
        for value in ("0", "false", ""):
            with self.subTest(value=value), patch.dict(os.environ, {"GIT_LFS_SKIP_SMUDGE": value}):
                self.assertEqual(_env()["GIT_LFS_SKIP_SMUDGE"], "1")
