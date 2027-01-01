"""Git LFS inspection must not confuse command errors with no matches."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, uses_lfs


class LFSDetectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git('init', '-q')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.git('config', 'core.autocrlf', 'false')

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root)

    def commit(self):
        self.git('add', '.')
        self.git('commit', '--allow-empty', '-qm', 'fixture')

    def test_missing_head_is_not_a_negative_result(self):
        with self.assertRaisesRegex(GitError, 'LFS attribute inspection failed'):
            uses_lfs(self.root)

    def test_no_attributes_or_unrelated_attributes(self):
        self.commit()
        self.assertFalse(uses_lfs(self.root))
        (self.root / '.gitattributes').write_bytes(b'*.txt text\n')
        self.commit()
        self.assertFalse(uses_lfs(self.root))

    def test_root_and_nested_lfs_attributes(self):
        root_attr = self.root / '.gitattributes'
        root_attr.write_bytes(b'*.bin filter=lfs diff=lfs merge=lfs -text\n')
        self.commit()
        self.assertTrue(uses_lfs(self.root))
        root_attr.unlink()
        nested = self.root / 'space name' / 'nested'
        nested.mkdir(parents=True)
        (nested / '.gitattributes').write_bytes(b'*.bin filter=lfs -text\n')
        self.commit()
        self.assertTrue(uses_lfs(self.root))

    def test_unexpected_status_fails_closed(self):
        for code in (2, 128, -9):
            with self.subTest(code=code), patch('cloneparity.gitutil.git_returncode', return_value=code):
                with self.assertRaisesRegex(GitError, 'LFS attribute inspection failed'):
                    uses_lfs(self.root)
