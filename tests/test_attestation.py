import base64
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from cloneparity.attestation import canonical, key_id, pae, pins, sign, verify, statement


def supported_openssl():
    if not shutil.which('openssl'):
        return False
    try:
        return subprocess.check_output(['openssl', 'version'], timeout=5).startswith(b'OpenSSL 3.')
    except (OSError, subprocess.SubprocessError):
        return False


@unittest.skipUnless(supported_openssl(), 'optional OpenSSL 3.x unavailable')
class AttestationTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.key, self.pub = Path(d.name)/'key.pem', Path(d.name)/'public.pem'
        subprocess.check_call(['openssl', 'genpkey', '-algorithm', 'ED25519', '-out', str(self.key)])
        self.key.chmod(0o600)
        subprocess.check_call(['openssl', 'pkey', '-in', str(self.key), '-pubout', '-out', str(self.pub)])
        self.kid = key_id(self.pub, False)
        self.expected = pins('repo:fixture', 'a'*40, 'b'*40, 'c'*64, 'ci:42', '2.0.0b1')
        self.report = dict(self.expected, schema=1, kind='cloneparity.commit-gate', status='full_pass',
                           scope='full', protected_paths=[], executed=True, source_unchanged=True,
                           cleanup_ok=True, runs=[{'status':'passed','phase':'command','exit_code':0}])

    def envelope(self):
        return sign(canonical(self.report), self.expected, self.key, self.kid, now=100)

    def check(self, env, expected=None, key=None, kid=None, now=101):
        return verify(canonical(env), expected or self.expected, key or self.pub, kid or self.kid, now=now)

    def test_round_trip_and_pae(self):
        self.assertEqual(pae(b'abc'), b'DSSEv1 28 application/vnd.in-toto+json 3 abc')
        pred = self.check(self.envelope())
        self.assertEqual(pred['verdict'], 'full_pass')
        self.assertEqual(pred['run_id'], 'ci:42')
        self.assertEqual(len(pred['report_sha256']), 64)

    def test_pins_expiry_and_clock_rollback(self):
        env = self.envelope()
        for k in self.expected:
            with self.subTest(k=k), self.assertRaises(ValueError):
                self.check(env, dict(self.expected, **{k: 'd'*40}))
        for now in (99, 3700):
            with self.assertRaises(ValueError):
                self.check(env, now=now)

    def test_tampered_payload_and_signature(self):
        env = self.envelope()
        payload = json.loads(base64.b64decode(env['payload']))
        payload['predicate']['successful_runs'] = 2
        env['payload'] = base64.b64encode(canonical(payload)).decode()
        with self.assertRaises(ValueError):
            self.check(env)
        env = self.envelope()
        env['signatures'][0]['sig'] = base64.b64encode(b'0'*64).decode()
        with self.assertRaises(ValueError):
            self.check(env)

    def test_untrusted_or_nonpassing_report_never_signed(self):
        for key, value in [('status','cached_full_pass'),('executed',False),('cleanup_ok',False),
                           ('protected_paths',['tests/a.py']),('runs',[]),('scope','affected'),
                           ('run_id','ci:old'),('repository','repo:other'),
                           ('execution_boundary','docker-linux')]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                sign(canonical(dict(self.report, **{key:value})), self.expected, self.key, self.kid)
        with self.assertRaises(ValueError):
            statement(b'{"schema":1,"schema":1}', self.expected, 100)
        with self.assertRaises(ValueError):
            sign(canonical(self.report), self.expected, self.key, '0'*64)

    def test_wrong_public_key(self):
        other = self.key.with_name('other.pem')
        other_pub = self.pub.with_name('other.pub')
        subprocess.check_call(['openssl','genpkey','-algorithm','ED25519','-out',str(other)])
        subprocess.check_call(['openssl','pkey','-in',str(other),'-pubout','-out',str(other_pub)])
        with self.assertRaises(ValueError):
            self.check(self.envelope(), key=other_pub)
