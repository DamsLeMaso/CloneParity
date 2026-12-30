"""Offline in-toto/DSSE adapter for independently trusted commit-gate reports."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import time
from pathlib import Path
from .gitutil import stat_change_ns

TYPE = 'application/vnd.in-toto+json'
STATEMENT = 'https://in-toto.io/Statement/v1'
PREDICATE = 'https://github.com/DamsLeMaso/CloneParity/predicates/commit-gate/v1'
LIMIT = 1024 * 1024
OID = re.compile(r'[0-9a-f]{40}|[0-9a-f]{64}')
SHA = re.compile(r'[0-9a-f]{64}')
ED25519_SPKI = bytes.fromhex('302a300506032b6570032100')


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True,
                      allow_nan=False).encode('ascii')


def pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def decode(raw):
    if len(raw) > LIMIT:
        raise ValueError('evidence exceeds size limit')
    return json.loads(raw, object_pairs_hook=pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('invalid JSON constant')))


def _stamp(st, change):
    return (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_nlink,
            st.st_mtime_ns, change, getattr(st, 'st_file_attributes', 0) & 0x400)


def _unsafe(st, limit, private):
    return (not stat.S_ISREG(st.st_mode) or st.st_size > limit or st.st_nlink != 1
            or getattr(st, 'st_file_attributes', 0) & 0x400
            or (private and os.name != 'nt' and st.st_mode & 0o077))


def read(path, limit=LIMIT, private=False):
    path = Path(path)
    st = path.lstat()
    if _unsafe(st, limit, private):
        raise ValueError('unsafe evidence or key file')
    before_change = stat_change_ns(st, path=path)
    before_stamp = _stamp(st, before_change)
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError('unsafe evidence or key file') from exc
    try:
        opened = os.fstat(fd)
        if (_unsafe(opened, limit, private)
                or _stamp(opened, stat_change_ns(opened, fd=fd)) != before_stamp):
            raise ValueError('unsafe evidence or key file')
        chunks = []
        remaining = limit + 1
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b''.join(chunks)
        after = os.fstat(fd)
        after_stamp = _stamp(after, stat_change_ns(after, fd=fd))
    finally:
        os.close(fd)
    if len(raw) != st.st_size or len(raw) > limit or after_stamp != before_stamp:
        raise ValueError('input changed or exceeds size limit')
    return raw


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def pae(payload):
    kind = TYPE.encode('ascii')
    return b'DSSEv1 %d %s %d %s' % (len(kind), kind, len(payload), payload)


def pins(subject, base, candidate, policy, run_id, version, boundary="host-trusted"):
    if (not OID.fullmatch(base) or not OID.fullmatch(candidate) or len(base) != len(candidate)
            or boundary not in {'host-trusted', 'docker-linux'}
            or not SHA.fullmatch(policy) or any(not x or len(x) > 1024 or any(ord(c) < 32 for c in x)
                                                  for x in (subject, run_id, version))):
        raise ValueError('invalid trusted identity pins')
    return {'repository': subject, 'base': base, 'candidate': candidate, 'policy_sha256': policy,
            'run_id': run_id, 'version': version, 'execution_boundary': boundary}


def statement(raw, expected, now):
    report = decode(raw)
    if (not isinstance(report, dict) or type(report.get('schema')) is not int or report['schema'] != 1
            or report.get('kind') != 'cloneparity.commit-gate' or report.get('status') != 'full_pass'
            or report.get('scope') != 'full' or report.get('protected_paths') != []
            or any(report.get(k) is not True for k in ('executed', 'source_unchanged', 'cleanup_ok'))
            or any(report.get(k) != v for k, v in expected.items())):
        raise ValueError('report is not a matching fresh full pass')
    runs = report.get('runs')
    if (not isinstance(runs, list) or not 1 <= len(runs) <= 3
            or any(not isinstance(r, dict) or r.get('status') != 'passed' or r.get('phase') != 'command'
                   or type(r.get('exit_code')) is not int or r['exit_code'] != 0 for r in runs)):
        raise ValueError('report lacks successful command evidence')
    algorithm = 'gitCommit' if len(expected['candidate']) == 40 else 'gitCommitSha256'
    return {'_type': STATEMENT, 'subject': [{'name': expected['repository'], 'digest': {algorithm: expected['candidate']}}],
            'predicateType': PREDICATE, 'predicate': dict(expected, verdict='full_pass',
                report_sha256=sha(raw), issued_unix=now, successful_runs=len(runs))}


def openssl(*args):
    # The executable and its config are part of the trusted signer/verifier host.
    result = subprocess.run(['openssl', *map(str, args)], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
    if result.returncode:
        raise ValueError('OpenSSL operation failed')
    return result.stdout


def key_id(path, private):
    der = openssl('pkey', *([] if private else ['-pubin']), '-in', path,
                  '-passin', 'pass:', '-pubout', '-outform', 'DER')
    if len(der) != len(ED25519_SPKI) + 32 or not der.startswith(ED25519_SPKI):
        raise ValueError('only Ed25519 keys are supported')
    return sha(der)


def sign(raw, expected, private_key, expected_key, now=None):
    now = int(time.time()) if now is None else now
    payload = canonical(statement(raw, expected, now))
    with tempfile.TemporaryDirectory(prefix='cp-sign-') as d:
        key, message = Path(d)/'key.pem', Path(d)/'message'
        key.write_bytes(read(private_key, 16384, private=True))
        key.chmod(0o600)
        kid = key_id(key, True)
        if kid != expected_key:
            raise ValueError('unexpected signing key')
        message.write_bytes(pae(payload))
        sig = openssl('pkeyutl', '-sign', '-rawin', '-inkey', key, '-passin', 'pass:', '-in', message)
    if len(sig) != 64:
        raise ValueError('invalid Ed25519 signature length')
    return {'payloadType': TYPE, 'payload': base64.b64encode(payload).decode('ascii'),
            'signatures': [{'keyid': kid, 'sig': base64.b64encode(sig).decode('ascii')}]}


def verify(raw, expected, public_key, expected_key, max_age=3600, now=None):
    now = int(time.time()) if now is None else now
    if not 1 <= max_age <= 86400:
        raise ValueError('invalid attestation lifetime')
    env = decode(raw)
    if (not isinstance(env, dict) or set(env) != {'payloadType', 'payload', 'signatures'}
            or env['payloadType'] != TYPE or not isinstance(env['signatures'], list)
            or len(env['signatures']) != 1 or not isinstance(env['signatures'][0], dict)):
        raise ValueError('unsupported DSSE envelope')
    sig = env['signatures'][0]
    if set(sig) != {'keyid', 'sig'} or sig['keyid'] != expected_key:
        raise ValueError('unexpected signature identity')
    payload = base64.b64decode(env['payload'], validate=True)
    signature = base64.b64decode(sig['sig'], validate=True)
    if len(signature) != 64:
        raise ValueError('invalid signature length')
    with tempfile.TemporaryDirectory(prefix='cp-verify-') as d:
        key, message, signature_file = (Path(d)/n for n in ('public.pem', 'message', 'signature'))
        key.write_bytes(read(public_key, 16384))
        if key_id(key, False) != expected_key:
            raise ValueError('unexpected trusted public key')
        message.write_bytes(pae(payload))
        signature_file.write_bytes(signature)
        openssl('pkeyutl', '-verify', '-rawin', '-pubin', '-inkey', key, '-in', message,
                '-sigfile', signature_file)
    doc = decode(payload)
    algorithm = 'gitCommit' if len(expected['candidate']) == 40 else 'gitCommitSha256'
    subject = [{'name': expected['repository'], 'digest': {algorithm: expected['candidate']}}]
    if (not isinstance(doc, dict) or doc.get('_type') != STATEMENT or doc.get('predicateType') != PREDICATE
            or doc.get('subject') != subject or not isinstance(doc.get('predicate'), dict)):
        raise ValueError('unexpected signed statement')
    pred = doc['predicate']
    if (any(pred.get(k) != v for k, v in expected.items()) or pred.get('verdict') != 'full_pass'
            or not isinstance(pred.get('report_sha256'), str) or not SHA.fullmatch(pred['report_sha256'])
            or type(pred.get('successful_runs')) is not int or not 1 <= pred['successful_runs'] <= 3
            or type(pred.get('issued_unix')) is not int or not 0 <= now - pred['issued_unix'] < max_age):
        raise ValueError('stale or mismatched signed evidence')
    return pred


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('sign', 'verify'))
    for name in ('input', 'key', 'key-id', 'subject', 'base', 'candidate', 'policy', 'run-id', 'version'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--boundary', required=True, choices=('host-trusted', 'docker-linux'))
    parser.add_argument('--max-age', type=int, default=3600)
    args = parser.parse_args(argv)
    try:
        expected = pins(args.subject, args.base, args.candidate, args.policy, args.run_id, args.version, args.boundary)
        if not SHA.fullmatch(args.key_id):
            raise ValueError('invalid key fingerprint')
        raw = read(args.input)
        result = (sign(raw, expected, args.key, args.key_id) if args.action == 'sign'
                  else verify(raw, expected, args.key, args.key_id, args.max_age))
        print(canonical(result).decode('ascii'))
        return 0
    except (ValueError, TypeError, OSError, subprocess.SubprocessError, RecursionError):
        # Avoid echoing raw evidence, key bytes or subprocess output.
        print('Attestation refused: invalid, unavailable or mismatched evidence.', file=__import__('sys').stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
