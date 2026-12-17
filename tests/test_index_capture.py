"""Index evidence must include visibility flags at both snapshot boundaries."""
import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.engine import UsageError
from cloneparity.gitutil import git
from cloneparity.proof import _capture, _checked_index, _file_info


class IndexCaptureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git('init', '-q')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.git('config', 'core.autocrlf', 'false')
        for name in ('a.txt', 'space name.txt', 'accent-é.txt'):
            (self.root / name).write_bytes(b'base\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'base')

    def git(self, *args):
        subprocess.check_call(['git', *args], cwd=self.root)

    def test_digest_compatible_with_stage_only_output(self):
        expected = git(['ls-files', '--stage', '-z'], self.root)
        self.assertEqual(_checked_index(self.root), expected)
        self.assertEqual(_capture(self.root, 1024).index_digest,
                         hashlib.sha256(expected.encode('utf-8')).hexdigest())

    def test_flags_refused_at_initial_capture(self):
        for flag in ('assume-unchanged', 'skip-worktree'):
            with self.subTest(flag=flag):
                self.git('update-index', '--'+flag, 'a.txt')
                with self.assertRaisesRegex(UsageError, 'sparse or assume-unchanged'):
                    _capture(self.root, 1024)
                self.git('update-index', '--no-'+flag, 'a.txt')

    def test_flag_change_during_capture_refused(self):
        (self.root/'a.txt').write_bytes(b'changed\n')
        for flag in ('assume-unchanged', 'skip-worktree'):
            def flip(*args, **kwargs):
                result = _file_info(*args, **kwargs)
                self.git('update-index', '--'+flag, 'space name.txt')
                return result
            with self.subTest(flag=flag), patch('cloneparity.proof._file_info', side_effect=flip):
                with self.assertRaisesRegex(UsageError, 'sparse or assume-unchanged'):
                    _capture(self.root, 1024)
            self.git('update-index', '--no-'+flag, 'space name.txt')

    def test_empty_index(self):
        self.git('rm', '-q', '-r', '.')
        self.assertEqual(_checked_index(self.root), '')
        self.assertEqual(_capture(self.root, 1024).index_digest, hashlib.sha256(b'').hexdigest())
