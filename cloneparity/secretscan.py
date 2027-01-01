"""Secret detection (by name and by content) and redaction of report text.

Detection is deliberately conservative: a withheld file can make an analysis
inconclusive, but a copied secret could end up in a clone, in test output or
in a report.
"""

from __future__ import annotations

import os
import re
import stat
from fnmatch import fnmatchcase
from pathlib import Path
from .gitutil import stat_change_ns

NAME_PATTERNS = (
    ".env", ".env.*", "*.env", ".envrc",
    "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "*.kdbx", "*.ppk",
    "*.tfvars", "*.tfstate", "*.tfstate.backup",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*",
    ".npmrc", ".pypirc", ".netrc", "_netrc", ".htpasswd", ".git-credentials", ".pgpass",
    "credentials", "credentials.json", "credentials.yml", "credentials.yaml",
    "secrets.*", "secret.*", "*.secret", "*.secrets",
    "service-account*.json", "client_secret*.json",
    ".ssh", ".aws", ".gnupg", ".docker", ".kube",
)

# Templates are meant to be shared.
SAFE_PATTERNS = ("*.example", "*.sample", "*.template", "*.dist", "*.tmpl")

# Third-party trees: names are still checked, contents are not scanned (they
# are large and full of test fixtures that look like keys).
THIRD_PARTY_DIRS = {
    "node_modules", "bower_components", ".venv", "venv", "site-packages", "vendor",
    ".tox", ".nox", "target", ".gradle", "Pods", ".m2", ".cargo", ".pnpm-store",
}

# Folders that a package manager fills from public packages. There, these names
# are ordinary modules, type stubs or public certificates (`certifi/cacert.pem`),
# and leaving them out breaks the package. Their content is read instead.
PACKAGE_DIRS = {"node_modules", "bower_components", "site-packages"}
PACKAGE_NAMES = ("*.pem", "credentials", "credentials.json", "secrets.*", "secret.*")

MAX_SCAN_BYTES = 512 * 1024

# (rule name, regex). When a regex has a group named "v", only that group is
# the secret value (used for redaction); otherwise the whole match is.
_RULES = [
    # The whole block, or the key lines that follow a cut header, so redaction hides the key itself.
    ("private-key", r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"
                    r"(?:[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|(?:\r?\n[A-Za-z0-9+/=]+)*)"),
    ("aws-access-key", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("github-token", r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    ("github-pat", r"\bgithub_pat_[A-Za-z0-9_]{22,}\b"),
    ("gitlab-token", r"\bglpat-[A-Za-z0-9_\-]{20,}\b"),
    ("slack-token", r"\bxox[abprs]-[A-Za-z0-9\-]{10,}\b"),
    ("google-api-key", r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    ("stripe-key", r"\b[rs]k_live_[0-9A-Za-z]{20,}\b"),
    ("anthropic-key", r"\bsk-ant-[A-Za-z0-9_\-]{20,}\b"),
    ("openai-key", r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_\-]{32,}\b"),
    ("npm-token", r"\bnpm_[A-Za-z0-9]{36}\b"),
    ("pypi-token", r"\bpypi-[A-Za-z0-9_\-]{50,}\b"),
    ("jwt", r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),
    ("url-credentials", r"\b[a-z][a-z0-9+.\-]*://[^\s/:@]+:(?P<v>[^\s/@]{6,})@"),
    (
        "assignment",
        # Also as the end of a longer name (`DB_PASSWORD`): `_` is a word character for `\b`.
        r"(?i)(?<![A-Za-z0-9])(?:password|passwd|pwd|secret|secret[_-]?key|api[_-]?key|apikey|access[_-]?key"
        r"|auth[_-]?token|access[_-]?token|client[_-]?secret|private[_-]?key)\b[\"']?\s*[:=]\s*"
        r"[\"']?(?P<v>[A-Za-z0-9/+_.\-]{12,})",
    ),
]
_TEXT_RULES = [(name, re.compile(rx)) for name, rx in _RULES]
_BYTES_RULES = [(name, re.compile(rx.encode())) for name, rx in _RULES]

# Environment variable names whose values must never appear in a report.
SECRET_ENV_HINTS = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "API_KEY", "APIKEY",
                    "ACCESS_KEY", "PRIVATE_KEY", "CREDENTIAL", "AUTH", "DSN")


def _name(path: str) -> str:
    return path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower()


def is_secret_name(path: str) -> bool:
    """True if the last component of ``path`` has a well-known secret name."""
    name = _name(path)
    if any(fnmatchcase(name, p) for p in SAFE_PATTERNS):
        return False
    return any(fnmatchcase(name, p) for p in NAME_PATTERNS)


# Backwards-compatible alias.
is_secret = is_secret_name


def scan_bytes(data: bytes) -> str | None:
    """Name of the first content rule matching ``data``, or None."""
    if b"\0" in data[:8192]:
        return None  # binary
    for name, rx in _BYTES_RULES:
        if rx.search(data):
            return name
    return None


def in_third_party(rel: str) -> bool:
    return any(part in THIRD_PARTY_DIRS for part in rel.split("/")[:-1])


def _package_file(rel: str) -> bool:
    """A name that a published package may well use, inside an installed one."""
    *folders, name = rel.rstrip("/").split("/")
    return (any(part in PACKAGE_DIRS for part in folders)
            and any(fnmatchcase(name.lower(), p) for p in PACKAGE_NAMES))


class SecretGuard:
    """Decides whether a path may be copied into a clone. Results are cached
    by (path, size, mtime) so a tree is scanned once per analysis."""

    def __init__(self, allow: bool = False, scan_content: bool = True, allow_globs=()):
        self.allow = allow
        self.scan_content = scan_content
        self.allow_globs = list(allow_globs)
        self._cache: dict[tuple, str | None] = {}

    def allowed(self, rel: str) -> bool:
        parts = rel.rstrip("/").split("/")
        return any(fnmatchcase(rel, g) or any(fnmatchcase(p, g) for p in parts) for g in self.allow_globs)

    def reason(self, rel: str, src: Path | None = None) -> str | None:
        if self.allow or (self.allow_globs and self.allowed(rel)):
            return None
        named = is_secret_name(rel)
        if named and not _package_file(rel):
            return "secret file name"
        if src is None or not named and (not self.scan_content or in_third_party(rel)):
            return None  # what a folder holds is checked entry by entry
        def stamp(st, change):
            return (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_nlink,
                    st.st_mtime_ns, change,
                    getattr(st, "st_file_attributes", 0) & 0x400)
        try:
            st = os.lstat(src)
        except OSError:
            return "secret file name" if named else None
        if not stat.S_ISREG(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
            return "secret file name" if named else None
        if named and st.st_size > MAX_SCAN_BYTES:
            return "secret file name"  # its content would be read only in part
        before_change = stat_change_ns(st, path=src)
        before_stamp = stamp(st, before_change)
        key = (str(src), *before_stamp)
        if key in self._cache:
            return self._cache[key]
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(src, flags)
        except OSError:
            return "secret file name" if named else None
        try:
            opened = os.fstat(fd)
            if (stamp(opened, stat_change_ns(opened, fd=fd)) != before_stamp
                    or not stat.S_ISREG(opened.st_mode)):
                return "secret file name" if named else None
            chunks = []
            remaining = MAX_SCAN_BYTES
            while remaining > 0:
                chunk = os.read(fd, min(remaining, 1 << 20))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            data = b"".join(chunks)
            after = os.fstat(fd)
            after_stamp = stamp(after, stat_change_ns(after, fd=fd))
        finally:
            os.close(fd)
        if after_stamp != before_stamp:
            # The file changed while being scanned: do not cache a stale verdict.
            return "secret file name" if named else None
        rule = scan_bytes(data)
        verdict = f"secret-like content ({rule})" if rule else None
        self._cache[key] = verdict
        return verdict


def secret_env_values(environ: dict | None = None) -> list[str]:
    """Values of environment variables whose name suggests a secret."""
    env = os.environ if environ is None else environ
    values = []
    for name, value in env.items():
        upper = name.upper()
        # `_KEY` as a whole part of the name (`OPENAI_KEY`, `SSH_KEY_PATH`), not `_KEYRING`.
        keyed = upper.endswith("_KEY") or "_KEY_" in upper
        if (keyed or any(h in upper for h in SECRET_ENV_HINTS)) and len(value) >= 6:
            values.append(value)
    return values


def redact(text: str, extra_values: list[str] | tuple = ()) -> str:
    """Mask secret-looking values in ``text``."""
    if not text:
        return text
    for value in sorted(set(extra_values), key=len, reverse=True):
        if len(value) >= 6:
            text = text.replace(value, "[REDACTED]")
    for _name_, rx in _TEXT_RULES:
        def mask(m: re.Match) -> str:
            if "v" in rx.groupindex and m.group("v"):
                start, end = m.span("v")
                s0 = m.start()
                return m.group(0)[: start - s0] + "[REDACTED]" + m.group(0)[end - s0:]
            return "[REDACTED]"
        text = rx.sub(mask, text)
    return text
