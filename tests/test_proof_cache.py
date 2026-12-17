import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from cloneparity.proof_cache import FILENAME, identity, lookup, store, _regular, invalidate


class ProofCacheTests(unittest.TestCase):
    def test_exact_identity_ttl_and_clock_rollback(self):
        key = bytes(range(32))
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(lookup(d, key, 'a', 60, now=100)[0], 'miss')
            self.assertTrue(store(d, key, 'a', 60, now=100))
            self.assertEqual(lookup(d, key, 'a', 60, now=101), ('hit', 100))
            self.assertEqual(lookup(d, key, 'b', 60, now=101)[0], 'different_inputs')
            self.assertEqual(lookup(d, key, 'a', 60, now=160)[0], 'expired')
            self.assertEqual(lookup(d, key, 'a', 1, now=101)[0], 'expired')
            self.assertEqual(lookup(d, key, 'a', 60, now=99)[0], 'expired')
            self.assertTrue(store(d, key, 'b', 60, now=102))
            self.assertEqual(list(Path(d).iterdir()), [Path(d)/FILENAME])

    def test_tampering_and_wrong_key_never_reused_or_overwritten(self):
        key = bytes(range(32))
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(store(d, key, 'a', 60, now=100))
            path = Path(d)/FILENAME
            old = path.read_bytes()
            self.assertEqual(lookup(d, b'x'*32, 'a', 60, now=101)[0], 'unauthenticated')
            self.assertFalse(store(d, b'x'*32, 'b', 60, now=101))
            self.assertEqual(path.read_bytes(), old)
            data = json.loads(old)
            data['body']['identity'] = 'b'
            path.write_text(json.dumps(data))
            self.assertEqual(lookup(d, key, 'b', 60, now=101)[0], 'unauthenticated')
            self.assertFalse(store(d, key, 'b', 60, now=101))
            path.write_text('foreign user file')
            self.assertFalse(store(d, key, 'b', 60, now=101))
            self.assertEqual(path.read_text(), 'foreign user file')

    def test_fresh_attempt_invalidates_matching_receipt(self):
        key = bytes(range(32))
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(store(d, key, 'a', 60, now=100))
            self.assertTrue(invalidate(d, key, 'b'))
            self.assertEqual(lookup(d, key, 'a', 60, now=101)[0], 'hit')
            self.assertTrue(invalidate(d, key, 'a'))
            self.assertEqual(lookup(d, key, 'a', 60, now=101)[0], 'miss')

    def test_identity_binds_environment_manifest_and_policy(self):
        key = bytes(range(32))
        with patch.dict(os.environ, {'CP_FIXTURE': 'one'}, clear=True):
            a = identity(key, 'a', '/root', b'lock', 'git 1')
            self.assertEqual(a, identity(key, 'a', '/root', b'lock', 'git 1'))
            self.assertNotEqual(a, identity(key, 'b', '/root', b'lock', 'git 1'))
            self.assertNotEqual(a, identity(key, 'a', '/root', b'other', 'git 1'))
            self.assertNotEqual(a, identity(key, 'a', '/other', b'lock', 'git 1'))
            self.assertNotEqual(a, identity(key, 'a', '/root', b'lock', 'git 2'))
        with patch.dict(os.environ, {'CP_FIXTURE': 'two'}, clear=True):
            self.assertNotEqual(a, identity(key, 'a', '/root', b'lock', 'git 1'))

    def test_regular_key_and_link_refusal(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'key'
            path.write_bytes(b'x'*32)
            path.chmod(0o600)
            self.assertEqual(_regular(path, 32, private=True), b'x'*32)
            if os.name != 'nt':
                path.chmod(0o644)
                with self.assertRaises(ValueError):
                    _regular(path, 32, private=True)
                path.chmod(0o600)
            link = Path(d)/'link'
            try:
                link.symlink_to(path)
            except OSError:
                self.skipTest('symlinks unavailable')
            with self.assertRaises(ValueError):
                _regular(link, 32, private=True)


if __name__ == '__main__':
    unittest.main()
