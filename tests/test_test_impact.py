import hashlib
import json
import unittest
from cloneparity.test_impact import analyze

BASE = 'a' * 40
A = 'tests/test_core.py::test_a'
B = 'tests/test_core.py::test_b'
C = 'tests/test_other.py::test_c'


def raw(value):
    return json.dumps(value).encode()


def evidence(files, tests=None):
    cov = raw({'meta': {'show_contexts': True}, 'files': files})
    manifest = raw({'schema': 1, 'base': BASE, 'coverage_sha256': hashlib.sha256(cov).hexdigest(),
                    'tests': tests if tests is not None else {A: 20, B: 10, C: None}})
    return cov, manifest, hashlib.sha256(manifest).hexdigest()


class ImpactTests(unittest.TestCase):
    def analyze(self, files, changes, **kw):
        return analyze(*evidence(files), BASE, changes, **kw)

    def test_priority_rank_and_shared_context(self):
        files = {'core.py': {'contexts': {'1': ['', A+'|run', B+'|setup'], '2': [A+'|run']}},
                 'extra.py': {'contexts': {'3': [A+'|teardown']}}}
        r = self.analyze(files, [('core.py', 'changed'), ('extra.py', 'changed')])
        self.assertEqual(r['priority_tests'], [A, B])
        self.assertEqual(r['observed_test_count'], 2)
        self.assertIn('shared_or_unknown_context', r['fallback_reasons'])
        self.assertTrue(r['full_validation_required'])
        self.assertFalse(r['executed'])

    def test_ties_use_duration_and_output_budget(self):
        files = {'core.py': {'contexts': {'1': [A+'|run', B+'|run', C+'|run']}}}
        r = self.analyze(files, [('core.py', 'changed')], max_tests=2)
        self.assertEqual(r['priority_tests'], [B, A])
        self.assertEqual(r['omitted_priority_count'], 1)
        self.assertIn('output_budget', r['fallback_reasons'])

    def test_unknown_paths_deleted_protected_and_unrecognized_test(self):
        files = {'core.py': {'contexts': {'1': ['not-in-inventory|run']}}}
        r = self.analyze(files, [('core.py', 'deleted'), ('new.py', 'added'), ('config.py', 'changed')],
                         blocked=['config.py'])
        self.assertEqual(r['priority_tests'], [])
        self.assertEqual(set(r['fallback_reasons']), {'deleted_path', 'unobserved_or_added_path',
                         'protected_or_global_input', 'shared_or_unknown_context', 'no_observed_tests',
                         'no_priority_candidates'})

    def test_pins_reject_stale_bytes_and_base(self):
        cov, manifest, pin = evidence({})
        for args in [(cov+b' ', manifest, pin, BASE), (cov, manifest+b' ', pin, BASE),
                     (cov, manifest, pin, 'b'*40)]:
            with self.assertRaises(ValueError):
                analyze(*args, [])

    def test_invalid_paths_and_case_collisions(self):
        for files in ({'../outside.py': {}}, {'C:/temp.py': {}}, {'a.py': {}, 'A.py': {}}):
            with self.assertRaises(ValueError):
                self.analyze(files, [])

    def test_parameterized_node_id_with_pipe_is_exact(self):
        name = 'tests/test_core.py::test_a[x|y]'
        e = evidence({'core.py': {'contexts': {'1': [name+'|run']}}}, {name: 10})
        r = analyze(*e, BASE, [('core.py', 'changed')])
        self.assertEqual(r['priority_tests'], [name])
        self.assertEqual(r['fallback_reasons'], [])
