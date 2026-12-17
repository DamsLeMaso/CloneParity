"""Opt-in real-project shadow selection benchmark; never modifies installed code.
Requires NetworkX 3.6.1, pytest and pytest-cov/coverage already installed.
"""
import argparse
import hashlib
import importlib.metadata
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.test_impact import analyze

SUITES = ['networkx/algorithms/components/tests', 'networkx/algorithms/shortest_paths/tests',
          'networkx/algorithms/traversal/tests']
MUTANTS = [
    ('networkx/algorithms/components/connected.py', '0dd009a8220b08ce47c71afe8239958786f09209',
     '            yield c\n', '            yield set()\n'),
    ('networkx/algorithms/shortest_paths/unweighted.py', '4dffeb51825dca4c04ed09fffc48fc93a3d7e63d',
     '    return dict(_single_shortest_path_length(G._adj, nextlevel, cutoff))', '    return {}'),
    ('networkx/algorithms/traversal/breadth_first_search.py', '71076ebb03c445ca842b040ff86e3a2d4e719af1',
     '                    yield parent, child', '                    yield child, parent'),
]


def measure(repeats):
    dist = importlib.metadata.distribution('networkx')
    if dist.version != '3.6.1':
        raise ValueError('benchmark requires NetworkX 3.6.1')
    with tempfile.TemporaryDirectory(prefix='cp-networkx-') as tmp:
        root = Path(tmp)
        shutil.copytree(dist.locate_file('networkx'), root/'networkx',
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD='1', PYTHONDONTWRITEBYTECODE='1',
                   GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_AUTHOR_NAME='Fixture', GIT_AUTHOR_EMAIL='fixture@example.invalid',
                   GIT_COMMITTER_NAME='Fixture', GIT_COMMITTER_EMAIL='fixture@example.invalid')
        env.pop('PYTEST_ADDOPTS', None)
        env.pop('PYTHONPATH', None)
        def checked(command):
            return subprocess.check_output(command, cwd=root, env=env, text=True, timeout=120).strip()
        for path, oid, _, _ in MUTANTS:
            if checked(['git', 'hash-object', path]) != oid:
                raise ValueError('installed source does not match pinned upstream blob: ' + path)
        checked(['git', 'init', '-q'])
        checked(['git', 'add', 'networkx'])
        checked(['git', 'commit', '-qm', 'NetworkX installed fixture baseline'])
        base = checked(['git', 'rev-parse', 'HEAD'])
        pytest = [sys.executable, '-m', 'pytest']
        collected = checked(pytest + ['--collect-only', '-q', *SUITES])
        ids = [s for s in collected.splitlines() if s.startswith('networkx/') and '::' in s]
        if len(ids) != 262 or len(set(ids)) != len(ids):
            raise ValueError('unexpected collected suite')
        baseline = checked(pytest + ['-p', 'pytest_cov', '-q', *SUITES,
                           '--cov=networkx.algorithms.components', '--cov=networkx.algorithms.traversal',
                           '--cov=networkx.algorithms.shortest_paths', '--cov-context=test', '--cov-report='])
        checked([sys.executable, '-m', 'coverage', 'json', '--show-contexts',
                 '--include=' + ','.join(m[0] for m in MUTANTS), '-o', 'focused.json'])
        cov = (root/'focused.json').read_bytes()
        manifest = json.dumps(dict(schema=1, base=base, coverage_sha256=hashlib.sha256(cov).hexdigest(),
                                   tests=dict.fromkeys(ids))).encode()
        pin = hashlib.sha256(manifest).hexdigest()
        print(json.dumps({'baseline': baseline.splitlines()[-1], 'base': base, 'tests': len(ids),
                          'coverage_bytes': len(cov), 'networkx': dist.version,
                          'pytest': importlib.metadata.version('pytest'),
                          'pytest_cov': importlib.metadata.version('pytest-cov'),
                          'coverage': importlib.metadata.version('coverage')}), flush=True)
        def run(args):
            start = time.monotonic()
            proc = subprocess.run(pytest + ['-q', '--tb=no', *args], cwd=root, env=env,
                                  capture_output=True, text=True, timeout=120)
            elapsed = time.monotonic() - start
            failures = {s.split(' - ', 1)[0].removeprefix('FAILED ') for s in proc.stdout.splitlines()
                        if s.startswith('FAILED ')}
            if proc.returncode != 1 or not failures:
                raise RuntimeError('mutant did not produce expected ordinary test failures')
            return elapsed, failures
        for path, _, before, after in MUTANTS:
            target = root/path
            original = target.read_bytes()
            text = original.decode()
            if text.count(before) != 1:
                raise ValueError('mutation anchor mismatch')
            try:
                target.write_bytes(text.replace(before, after).encode())
                checked(['git', 'add', path])
                checked(['git', 'commit', '-qm', 'controlled fault'])
                candidate = checked(['git', 'rev-parse', 'HEAD'])
                if checked(['git', 'diff', '--name-status', base, candidate]) != 'M\t' + path:
                    raise RuntimeError('unexpected mutation scope')
                start = time.monotonic()
                plan = analyze(cov, manifest, pin, base, [(path, 'changed')], max_tests=512)
                planning_ms = 1000 * (time.monotonic() - start)
                selected = plan['priority_tests']
                if not selected:
                    raise RuntimeError('empty priority set')
                pairs = []
                missed = set()
                for i in range(repeats):
                    if i % 2:
                        priority, full = run(selected), run(SUITES)
                    else:
                        full, priority = run(SUITES), run(selected)
                    missed.update(full[1] - priority[1])
                    pairs.append({'full_seconds': full[0], 'priority_seconds': priority[0],
                                  'full_failures': len(full[1]), 'priority_failures': len(priority[1])})
                print(json.dumps({'path': path, 'candidate': candidate, 'selected': len(selected),
                                  'total': len(ids), 'full_median_seconds': statistics.median(p['full_seconds'] for p in pairs),
                                  'priority_median_seconds': statistics.median(p['priority_seconds'] for p in pairs),
                                  'planning_ms': planning_ms, 'missing_failures': sorted(missed),
                                  'pairs': pairs, 'fallback': plan['fallback_reasons']}), flush=True)
            finally:
                checked(['git', 'reset', '--hard', base])  # disposable fixture only


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repeats', type=int, choices=range(1, 6), default=2)
    measure(parser.parse_args().repeats)
