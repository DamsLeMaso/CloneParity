"""Opt-in real Docker fixture; only enabled by the dedicated Linux CI job."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.oci_executor import execute

PROBE = '''import os
from pathlib import Path
assert os.getuid() == 65532
assert set(os.listdir('/sys/class/net')) == {'lo'}
assert 'CP_HOST_FIXTURE_SECRET' not in os.environ
assert not Path('/var/run/docker.sock').exists()
assert os.getcwd() == '/work'
assert Path('probe.py').is_file()
status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
assert int(status['CapEff'].strip(), 16) == 0
assert status['NoNewPrivs'].strip() == '1'
for forbidden in ('/input/probe.py', '/etc/cloneparity-forbidden'):
    try:
        Path(forbidden).write_text('must not write')
    except OSError:
        pass
    else:
        raise AssertionError(forbidden)
Path('output.txt').write_text('container only')
Path('/tmp/result.txt').write_text('ephemeral')
'''


@unittest.skipUnless(os.environ.get('CP_OCI_TEST_IMAGE'), 'dedicated Docker integration job only')
class LiveOCITests(unittest.TestCase):
    def test_real_constraints_results_and_cleanup(self):
        docker = shutil.which('docker')
        self.assertIsNotNone(docker)
        config = dict(kind='docker-linux', image=os.environ['CP_OCI_TEST_IMAGE'],
                      docker_path=docker, memory_mib=512, work_mib=128, cpus=1, pids=64)
        def containers():
            return subprocess.check_output([docker, '--host', 'unix:///var/run/docker.sock', 'ps', '-aq',
                '--filter', 'label=io.cloneparity.executor=pilot'], text=True).splitlines()
        before = set(containers())
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            root.chmod(0o755)  # allow the numeric nonroot container user to read the fixture bind
            (root/'probe.py').write_text(PROBE)
            with patch.dict(os.environ, {'CP_HOST_FIXTURE_SECRET': 'not passed to container'}):
                self.assertEqual(execute(config, ['python','probe.py'], root, 30), 0)
                self.assertEqual(execute(config, ['python','-c','raise SystemExit(17)'], root, 30), 1)
                self.assertEqual(execute(config, ['python','-c','import time; time.sleep(60)'], root, 2), 125)
            self.assertEqual((root/'probe.py').read_text(), PROBE)
            self.assertFalse((root/'output.txt').exists())
        self.assertEqual(set(containers()), before)
