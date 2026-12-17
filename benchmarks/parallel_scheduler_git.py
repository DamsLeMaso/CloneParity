"""Controlled real-project scheduler benchmark; uses Git transport checkouts.
Not a measurement of the full assurance implementation or object-copy path.
"""
import importlib.metadata as md
import os
import shutil
import subprocess
import sys
import tempfile
import time
import json
from pathlib import Path
from cloneparity.batch_scheduler import run_waves

SUITES = ('components', 'shortest_paths', 'traversal')
ENV = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD='1', PYTHONDONTWRITEBYTECODE='1',
           GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
           GIT_AUTHOR_NAME='Fixture', GIT_AUTHOR_EMAIL='fixture@example.invalid',
           GIT_COMMITTER_NAME='Fixture', GIT_COMMITTER_EMAIL='fixture@example.invalid')
ENV.pop('PYTEST_ADDOPTS', None)
ENV.pop('PYTHONPATH', None)


def run(cwd, argv):
    p = subprocess.run(argv, cwd=cwd, env=ENV, capture_output=True, text=True, timeout=120)
    if p.returncode:
        raise RuntimeError(str(argv) + '\n' + p.stdout[-1000:] + p.stderr[-1000:])
    return p.stdout.strip()


def git(cwd, *args):
    return run(cwd, ['git', *args])


def measure(source, parent, mode, jobs):
    work = Path(tempfile.mkdtemp(dir=parent))
    start = time.monotonic()
    seed = work / 'seed.git'
    head = git(source, 'rev-parse', 'HEAD')
    if mode == 'shared':
        git(work, 'clone', '--quiet', '--bare', '--no-local', str(source), str(seed))
    def stable():
        return git(source, 'rev-parse', 'HEAD') == head and not git(source, 'status', '--porcelain')
    def execute(suite, cancel):
        assert not cancel.is_set()
        local_seed = seed if mode == 'shared' else work / (suite + '.git')
        if mode != 'shared':
            git(work, 'clone', '--quiet', '--bare', '--no-local', str(source), str(local_seed))
        dest = work / suite
        git(work, 'clone', '--quiet', '--no-local', str(local_seed), str(dest))
        assert git(dest, 'rev-parse', 'HEAD') == head
        assert not git(dest, 'status', '--porcelain')
        out = run(dest, [sys.executable, '-m', 'pytest', '-q', 'networkx/algorithms/' + suite + '/tests'])
        result = out.splitlines()[-1].split(' in ')[0]
        shutil.rmtree(dest)
        if mode != 'shared':
            shutil.rmtree(local_seed)
        return suite, result
    try:
        results, complete = run_waves(list(SUITES), jobs, execute, stable)
        assert complete and stable()
    finally:
        shutil.rmtree(work)
    return dict(mode=mode, jobs=jobs, seconds=round(time.monotonic()-start, 4), results=results)


def main():
    dist = md.distribution('networkx')
    assert dist.version == '3.6.1'
    with tempfile.TemporaryDirectory(prefix='cp-scheduler-nx-') as tmp:
        parent = Path(tmp)
        source = parent / 'source'
        source.mkdir()
        shutil.copytree(dist.locate_file('networkx'), source / 'networkx', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        git(source, 'init', '-q')
        git(source, 'add', '.')
        git(source, 'commit', '-qm', 'NetworkX installed fixture')
        expected = None
        modes = [('separate',1),('shared',1),('shared',3)]
        for order in (modes, list(reversed(modes))):
            for mode,jobs in order:
                r = measure(source, parent, mode, jobs)
                if expected is None:
                    expected = r['results']
                assert r['results'] == expected, r
                print(json.dumps(r), flush=True)

if __name__ == '__main__':
    main()
