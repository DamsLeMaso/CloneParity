"""Real Git and subprocess regressions for bounded enterprise delta capture."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from cloneparity.commit_delta import DeltaError, _capture_bounded, committed_delta


class DeltaGuardTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.env = dict(os.environ, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_AUTHOR_NAME='Fixture', GIT_AUTHOR_EMAIL='fixture@example.invalid',
                        GIT_COMMITTER_NAME='Fixture', GIT_COMMITTER_EMAIL='fixture@example.invalid')

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, env=self.env).decode().strip()

    def test_removed_gitlink_not_hidden_by_config(self):
        self.git('init', '-q')
        self.git('commit', '--allow-empty', '-qm', 'initial')
        oid = self.git('rev-parse', 'HEAD')
        self.git('update-index', '--add', '--cacheinfo', '160000,' + oid + ',sub')
        self.git('commit', '-qm', 'add gitlink')
        base = self.git('rev-parse', 'HEAD')
        self.git('update-index', '--force-remove', 'sub')
        self.git('commit', '-qm', 'remove gitlink')
        candidate = self.git('rev-parse', 'HEAD')
        self.git('config', 'diff.ignoreSubmodules', 'all')
        self.assertEqual(self.git('diff', '--raw', base, candidate), '')
        with self.assertRaisesRegex(DeltaError, 'submodule'):
            committed_delta(self.root, self.env, base, candidate)

    def test_protected_rename_still_visible_with_diff_settings(self):
        self.git('init', '-q')
        (self.root/'test_probe.py').write_bytes(b'assert True\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'base')
        base = self.git('rev-parse', 'HEAD')
        self.git('mv', 'test_probe.py', 'other.py')
        self.git('commit', '-qm', 'rename')
        self.git('config', 'diff.renames', 'true')
        self.git('config', 'diff.relative', 'true')
        self.git('config', 'color.ui', 'always')
        self.assertEqual(committed_delta(self.root, self.env, base, self.git('rev-parse', 'HEAD')),
                         [('other.py', 'changed'), ('test_probe.py', 'deleted')])

    def capture(self, code, timeout=5, limit=1024):
        return _capture_bounded([sys.executable, '-c', code], self.root, self.env, timeout, limit)

    def test_silent_command_and_partial_output_are_bounded(self):
        for code in ('import time; time.sleep(60)',
                     'import time; print("partial", flush=True); time.sleep(60)'):
            with self.subTest(code=code):
                start = time.monotonic()
                with self.assertRaisesRegex(DeltaError, 'timed out'):
                    self.capture(code, timeout=.3)
                self.assertLess(time.monotonic() - start, 5)

    def test_oversized_output_is_refused_without_waiting_for_exit(self):
        start = time.monotonic()
        with self.assertRaisesRegex(DeltaError, 'byte budget'):
            self.capture('import sys,time; sys.stdout.buffer.write(b"x"*4096); sys.stdout.flush(); time.sleep(60)')
        self.assertLess(time.monotonic() - start, 5)

    def test_exact_limit_and_nonzero_status_preserved(self):
        self.assertEqual(self.capture('import sys; sys.stdout.buffer.write(b"x"*1024); sys.exit(7)'),
                         (7, b'x'*1024))

    @unittest.skipIf(os.name == 'nt', 'POSIX inherited pipe fixture')
    def test_child_inheriting_stdout_does_not_hold_git_reader(self):
        start = time.monotonic()
        code = 'import subprocess,sys; subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"])'
        with self.assertRaisesRegex(DeltaError, 'timed out'):
            self.capture(code, timeout=.4)
        self.assertLess(time.monotonic() - start, 5)


if __name__ == '__main__':
    unittest.main()
