import json
import random
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from cloneparity.graph_cache import cached_graph, FILENAME
from cloneparity.inference import python_graph


class IncrementalTests(unittest.TestCase):
    def compare(self, directory, files, roots):
        expected = python_graph(files, roots)
        actual, stats = cached_graph(directory, files, 'python', roots,
                                     lambda: python_graph(files, roots), incremental_python=True)
        self.assertEqual(expected.edges, actual.edges)
        self.assertEqual(expected.issues, actual.issues)
        self.assertEqual(expected.issue_count, actual.issue_count)
        self.assertEqual(expected.edge_count, actual.edge_count)
        return stats

    def test_change_add_remove_rename_and_root_change(self):
        files = {'pkg/__init__.py': b'', 'pkg/api.py': b'from . import core',
                 'pkg/core.py': b'import foo', 'foo.py': b'pass', 'bar.py': b'pass',
                 'tests/test_api.py': b'import pkg.api', 'broken.py': b'if'}
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.compare(d, files, ['.'])['parsed_files'], 7)
            self.assertEqual(self.compare(d, files, ['.'])['status'], 'hit')
            files['pkg/core.py'] = b'import bar'
            s = self.compare(d, files, ['.'])
            self.assertEqual((s['parsed_files'], s['reused_facts']), (1, 6))
            files['pkg/new.py'] = files.pop('pkg/core.py')
            s = self.compare(d, files, ['.'])
            self.assertEqual((s['parsed_files'], s['reused_facts']), (1, 6))
            files['pkg/core.py'] = b'pass'
            self.assertEqual(self.compare(d, files, ['.'])['parsed_files'], 1)
            self.assertEqual(self.compare(d, files, ['pkg'])['parsed_files'], 0)
            del files['pkg/core.py']
            self.assertEqual(self.compare(d, files, ['pkg'])['parsed_files'], 0)
            self.assertEqual(list(Path(d).iterdir()), [Path(d)/FILENAME])

    def test_corrupt_facts_never_reused(self):
        files = {'a.py': b'import b', 'b.py': b'pass'}
        with tempfile.TemporaryDirectory() as d:
            self.compare(d, files, ['.'])
            path = Path(d)/FILENAME
            data = json.loads(path.read_text())
            data['python_facts']['a.py'][1] = [['i', 'c']]
            path.write_text(json.dumps(data))
            files['b.py'] = b'pass\n'
            self.assertEqual(self.compare(d, files, ['.'])['reused_facts'], 0)

    def test_bounded_facts_fallback_preserves_graph_cache(self):
        files = {f'm{i}.py': b'import missing' for i in range(40)}
        with tempfile.TemporaryDirectory() as d:
            with patch('cloneparity.graph_cache.MAX_CACHE_BYTES', 2000):
                s = self.compare(d, files, ['.'])
                self.assertTrue(s['stored'])
                self.assertFalse(s['facts_stored'])
                self.assertLessEqual((Path(d)/FILENAME).stat().st_size, 2000)
                self.assertEqual(self.compare(d, files, ['.'])['status'], 'hit')

    def test_random_edits_preserve_fresh_graph(self):
        rng = random.Random(20261217)
        files = {f'm{i}.py': f'import m{(i+1)%24}\n'.encode() for i in range(24)}
        with tempfile.TemporaryDirectory() as d:
            self.compare(d, files, ['.'])
            for i in range(200):
                k = f'm{rng.randrange(30)}.py'
                if rng.randrange(4) == 0:
                    files.pop(k, None)
                else:
                    files[k] = rng.choice([b'if', b'pass', f'import m{rng.randrange(30)}'.encode(), b'from m0 import *'])
                self.compare(d, files, ['.'])

if __name__ == '__main__':
    unittest.main()
