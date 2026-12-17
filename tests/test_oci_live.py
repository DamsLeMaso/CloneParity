"""Opt-in real Docker fixture; only enabled by the dedicated Linux CI job."""
import os
import hashlib
import json
import sys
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


    def test_committed_candidate_to_signed_evidence(self):
        from cloneparity import __version__
        from cloneparity.attestation import canonical, key_id, pins, sign, verify
        from cloneparity.ci_policy import bind
        docker = shutil.which('docker')
        openssl = shutil.which('openssl')
        self.assertIsNotNone(docker)
        self.assertIsNotNone(openssl)
        config = dict(kind='docker-linux', image=os.environ['CP_OCI_TEST_IMAGE'],
                      docker_path=docker, memory_mib=512, work_mib=128, cpus=1, pids=64)
        with tempfile.TemporaryDirectory() as d:
            parent = Path(d)
            root = parent/'candidate'
            root.mkdir()
            def git(*args):
                return subprocess.check_output(['git', *args], cwd=root, text=True).strip()
            git('init', '-q')
            git('config', 'user.name', 'Fixture')
            git('config', 'user.email', 'fixture@example.invalid')
            git('config', 'core.autocrlf', 'false')
            (root/'probe.py').write_text(PROBE + "\nassert Path('app.txt').read_text() == 'good'\n")
            (root/'app.txt').write_text('bad')
            git('add', '.')
            git('commit', '-qm', 'approved failing baseline')
            base = git('rev-parse', 'HEAD')
            policy = parent/'policy.json'
            template = json.dumps(dict(schema=1, full=['python', 'probe.py'],
                                       components={}, protected=['probe.py'], executor=config)).encode()
            policy.write_bytes(bind(template, hashlib.sha256(template).hexdigest(), base))
            policy_pin = hashlib.sha256(policy.read_bytes()).hexdigest()
            (root/'app.txt').write_text('good')
            git('add', 'app.txt')
            git('commit', '-qm', 'candidate fixes failure')
            candidate = git('rev-parse', 'HEAD')
            report = parent/'evidence.json'
            def gate(oid, run_id, report_path):
                command = [sys.executable, '-m', 'cloneparity', 'commit-gate',
                           '--repo', str(root), '--candidate', oid, '--policy', str(policy),
                           '--expect-policy', policy_pin, '--subject', 'fixture/enterprise',
                           '--run-id', run_id, '--timeout', '30', '--report', str(report_path)]
                result = subprocess.run(command, capture_output=True, text=True, timeout=120)
                self.assertTrue(report_path.is_file(), result.stdout + result.stderr)
                return result, json.loads(report_path.read_bytes())
            with patch.dict(os.environ, {'CP_HOST_FIXTURE_SECRET': 'must not enter candidate'}):
                result, data = gate(candidate, 'fixture-pass', report)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(data['status'], 'full_pass')
            self.assertEqual(data['execution_boundary'], 'docker-linux')
            self.assertTrue(data['source_unchanged'] and data['cleanup_ok'])
            self.assertFalse((root/'output.txt').exists())
            self.assertEqual(git('status', '--porcelain'), '')
            # Generate the signing key only after candidate execution.
            private, public = parent/'private.pem', parent/'public.pem'
            subprocess.check_call([openssl, 'genpkey', '-algorithm', 'ED25519', '-out', str(private)])
            private.chmod(0o600)
            subprocess.check_call([openssl, 'pkey', '-in', str(private), '-pubout', '-out', str(public)])
            expected = pins('fixture/enterprise', base, candidate, policy_pin,
                            'fixture-pass', __version__, 'docker-linux')
            kid = key_id(public, False)
            envelope = sign(report.read_bytes(), expected, private, kid)
            predicate = verify(canonical(envelope), expected, public, kid)
            self.assertEqual(predicate['candidate'], candidate)
            self.assertEqual(predicate['report_sha256'], hashlib.sha256(report.read_bytes()).hexdigest())
            self.assertEqual(predicate['execution_boundary'], 'docker-linux')
            private.unlink()
            public.unlink()
            (root/'app.txt').write_text('bad')
            git('add', 'app.txt')
            git('commit', '-qm', 'regression')
            failed_oid = git('rev-parse', 'HEAD')
            result, failed = gate(failed_oid, 'fixture-fail', parent/'failed.json')
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertEqual(failed['status'], 'failed')
            self.assertTrue(failed['cleanup_ok'])
            (root/'probe.py').write_text('raise SystemExit(0)\n')
            git('add', 'probe.py')
            git('commit', '-qm', 'weaken evaluator')
            tampered_oid = git('rev-parse', 'HEAD')
            result, blocked = gate(tampered_oid, 'fixture-blocked', parent/'blocked.json')
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertEqual(blocked['status'], 'protected_changes_require_review')
            self.assertFalse(blocked['executed'])
