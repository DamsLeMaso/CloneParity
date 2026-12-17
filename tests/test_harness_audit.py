import unittest
from cloneparity.harness_audit import compare_python, MAX_BYTES


class AuditTests(unittest.TestCase):
    def test_removed_tests_and_checks(self):
        data = compare_python(b'def test_a():\n assert actual == expected\ndef test_b():\n assert value\n',
                              b'def test_a():\n assert True\n')
        self.assertEqual(data['removed_test_definitions'], 1)
        self.assertEqual(data['removed_or_changed_checks'], 2)
        self.assertEqual(data['net_check_reduction'], 1)
        self.assertEqual(data['added_constant_truthy_assertions'], 1)
        self.assertEqual(data['status'], 'review_signals')

    def test_skip_decorator_call_and_empty_test(self):
        before = b'class Tests:\n def test_a(self):\n  self.assertEqual(1, 1)\n'
        after = b'class Tests:\n @unittest.skip("reason")\n def test_a(self):\n  pass\n @pytest.mark.xfail\n def test_b(self):\n  pytest.skip("reason")\n'
        data = compare_python(before, after)
        self.assertEqual(data['added_skip_markers'], 3)
        self.assertEqual(data['added_empty_or_constant_return_tests'], 1)
        self.assertEqual(data['removed_or_changed_checks'], 1)

    def test_format_and_assert_message_are_not_predicate_edits(self):
        before = b'def test_a():\n assert x==y, "old"\n'
        after = b'def test_a():\n    # formatting\n    assert x == y, "new"\n'
        self.assertEqual(compare_python(before, after)['status'], 'no_known_signals')

    def test_changes_are_hints_not_verdict(self):
        data = compare_python(b'def test_a():\n assert x > 0\n', b'def test_a():\n assert x > 5\n')
        self.assertEqual(data['removed_or_changed_checks'], 1)
        self.assertEqual(data['added_or_changed_checks'], 1)
        self.assertEqual(data['net_check_reduction'], 0)
        self.assertNotIn('passed', data)

    def test_deleted_added_and_invalid_inputs(self):
        self.assertEqual(compare_python(b'def test_a():\n pass\n', None)['removed_test_definitions'], 1)
        self.assertEqual(compare_python(None, b'def test_a():\n return 0\n')['added_empty_or_constant_return_tests'], 1)
        self.assertEqual(compare_python(b'if', b'pass')['status'], 'unavailable')
        self.assertEqual(compare_python(b' ' * (MAX_BYTES + 1), b'')['status'], 'unavailable')

    def test_duplicate_definitions_and_nested_scopes(self):
        before = b'class A:\n def test_x(self):\n  assert a\nclass B:\n def test_x(self):\n  assert b\n'
        after = b'class A:\n def test_x(self):\n  assert b\nclass B:\n def test_x(self):\n  assert a\n'
        self.assertEqual(compare_python(before, after)['removed_or_changed_checks'], 2)


class RepositoryAuditTests(unittest.TestCase):
    def test_exact_git_base_and_working_digest(self):
        import hashlib
        import os
        import subprocess
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from cloneparity.harness_audit import audit_protected
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'test_probe.py'
            path.write_bytes(b'def test_a():\n assert False\n')
            def git(*args):
                return subprocess.check_output(['git', *args], cwd=root)
            git('init', '-q')
            git('config', 'user.name', 'Fixture')
            git('config', 'user.email', 'fixture@example.invalid')
            git('config', 'core.autocrlf', 'false')
            git('add', '.')
            git('commit', '-qm', 'base')
            head = git('rev-parse', 'HEAD').decode().strip()
            raw = b'def test_a():\n assert True\n'
            path.write_bytes(raw)
            entry = SimpleNamespace(path='test_probe.py', kind='changed', size=len(raw),
                                    digest=hashlib.sha256(raw).hexdigest())
            snapshot = SimpleNamespace(head=head, entries=[entry])
            def run():
                return audit_protected(root, snapshot, ['test_probe.py', 'package.json'],
                                       os.environ, lambda root, name: root / name)
            result = run()
            self.assertEqual(result['files'][0]['added_constant_truthy_assertions'], 1)
            self.assertEqual(result['unsupported_non_python_files'], 1)
            self.assertTrue(result['advisory_only'])
            path.write_bytes(b'def test_a():\n assert 123\n')
            self.assertEqual(run()['files'][0]['status'], 'unavailable')

    def test_docstring_only_and_bare_class_skip(self):
        data = compare_python(b'class Tests:\n def test_a(self):\n  assert x\n',
                              b'@unittest.expectedFailure\nclass Tests:\n def test_a(self):\n  """nothing"""\n')
        self.assertEqual(data['added_skip_markers'], 1)
        self.assertEqual(data['added_empty_or_constant_return_tests'], 1)
