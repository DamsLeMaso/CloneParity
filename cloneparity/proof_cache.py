"""Explicit, authenticated local proof reuse for trusted, reproducible inputs.

Not a sandbox or remote attestation. The caller must control the signing key
and supply an environment manifest covering inputs outside the snapshot.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import platform
import stat
import sys
import tempfile
import time
from pathlib import Path
from .gitutil import stat_change_ns

FORMAT = "cloneparity-local-proof-v1"
FILENAME = "cloneparity-proof-v1.json"
MAX_RECEIPT_BYTES = 64 * 1024
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_TTL = 86400


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"),
                      allow_nan=False).encode("ascii")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def mac(key, value):
    return hmac.new(key, canonical(value), hashlib.sha256).hexdigest()


def _regular(path, limit, private=False):
    path = Path(path)
    before = path.lstat()
    if (not stat.S_ISREG(before.st_mode) or before.st_size > limit or before.st_nlink != 1
            or getattr(before, "st_file_attributes", 0) & 0x400
            or (private and os.name != "nt" and before.st_mode & 0o077)):
        raise ValueError("unsafe proof cache input")
    before_change = stat_change_ns(before, path=path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError("unsafe proof cache input") from exc
    try:
        opened = os.fstat(fd)
        if ((opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                or not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or opened.st_size != before.st_size or opened.st_size > limit
                or getattr(opened, "st_file_attributes", 0) & 0x400
                or (private and os.name != "nt" and opened.st_mode & 0o077)):
            raise ValueError("unsafe proof cache input")
        chunks = []
        remaining = limit + 1
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        after = os.fstat(fd)
        after_change = stat_change_ns(after, fd=fd)
    finally:
        os.close(fd)
    stamp = lambda s, change: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, change, s.st_mode)
    if len(raw) > limit:
        raise ValueError("unsafe proof cache input")
    if len(raw) != before.st_size or stamp(before, before_change) != stamp(after, after_change):
        raise ValueError("proof cache input changed")
    return raw


def identity(key, evidence_identity, root, manifest, git_version):
    """HMAC binds exact policy/snapshot and declared external inputs; no env values exported."""
    if len(key) != 32:
        raise ValueError("proof cache key must contain exactly 32 random bytes")
    code = [(p.name, sha(p.read_bytes())) for p in sorted(Path(__file__).parent.glob("*.py"))]
    return mac(key, [FORMAT, evidence_identity, str(root), sha(manifest), sys.version,
                     sys.executable, platform.platform(), git_version, code, sorted(os.environ.items())])


def _envelope(path):
    data = json.loads(_regular(path, MAX_RECEIPT_BYTES))
    if not isinstance(data, dict) or set(data) != {"format", "body", "mac"} or data["format"] != FORMAT:
        raise ValueError("unrecognized receipt")
    return data


def lookup(directory, key, expected, ttl, now=None):
    now = int(time.time()) if now is None else now
    if not 1 <= ttl <= MAX_TTL:
        raise ValueError("invalid proof cache lifetime")
    try:
        data = _envelope(Path(directory) / FILENAME)
        body = data["body"]
        if not isinstance(data["mac"], str) or not hmac.compare_digest(mac(key, body), data["mac"]):
            return "unauthenticated", None
        if (not isinstance(body, dict) or set(body) != {"identity", "created", "expires", "verdict"}
                or body["verdict"] != "full_pass" or type(body["created"]) is not int
                or type(body["expires"]) is not int or not 1 <= body["expires"] - body["created"] <= MAX_TTL):
            return "invalid", None
        if body["identity"] != expected:
            return "different_inputs", None
        if not body["created"] <= now < min(body["expires"], body["created"] + ttl):
            return "expired", None
        return "hit", body["created"]
    except FileNotFoundError:
        return "miss", None
    except (OSError, ValueError, RecursionError, TypeError, OverflowError):
        return "unavailable", None


def invalidate(directory, key, expected):
    """Remove an authenticated matching receipt before a fresh attempt."""
    path = Path(directory) / FILENAME
    try:
        data = _envelope(path)
        body = data["body"]
        if (isinstance(body, dict) and body.get("identity") == expected
                and isinstance(data["mac"], str)
                and hmac.compare_digest(mac(key, body), data["mac"])):
            path.unlink()
        return True
    except FileNotFoundError:
        return True
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        return False


def store(directory, key, expected, ttl, now=None):
    """Store only after caller verified a fresh full pass and stable inputs."""
    now = int(time.time()) if now is None else now
    if not 1 <= ttl <= MAX_TTL:
        raise ValueError("invalid proof cache lifetime")
    path = Path(directory) / FILENAME
    body = {"identity": expected, "created": now, "expires": now + ttl, "verdict": "full_pass"}
    raw = canonical({"format": FORMAT, "body": body, "mac": mac(key, body)})
    temp = None
    try:
        # Never overwrite an unrelated file or a receipt belonging to another key.
        if os.path.lexists(path):
            old = _envelope(path)
            if not isinstance(old["mac"], str) or not hmac.compare_digest(mac(key, old["body"]), old["mac"]):
                return False
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".cp-proof-cache-", delete=False) as stream:
            temp = Path(stream.name)
            stream.write(raw)
        if os.path.lexists(path):
            old = _envelope(path)
            if not isinstance(old["mac"], str) or not hmac.compare_digest(mac(key, old["body"]), old["mac"]):
                return False
            os.replace(temp, path)
        else:
            os.link(temp, path)
        return True
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        return False
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
