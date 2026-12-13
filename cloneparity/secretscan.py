"""Known secret file patterns. Matching paths are never copied into clones
unless the user explicitly passes --allow-secrets."""

from __future__ import annotations

from fnmatch import fnmatchcase

SECRET_PATTERNS = (
    ".env",
    ".env.*",
    "*.env",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "*.kdbx",
    "*.tfvars",
    "*.tfstate",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    ".npmrc",
    ".pypirc",
    ".netrc",
    "_netrc",
    ".htpasswd",
    ".git-credentials",
    "credentials",
    "credentials.json",
    "secrets.*",
    "secret.*",
    "service-account*.json",
    ".ssh",
    ".aws",
    ".gnupg",
    ".docker",
)

# Templates are meant to be shared and are not secrets.
SAFE_PATTERNS = (
    "*.example",
    "*.sample",
    "*.template",
    "*.dist",
)


def is_secret(path: str) -> bool:
    """Return True if the last component of ``path`` looks like a secret."""
    name = path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower()
    if any(fnmatchcase(name, p) for p in SAFE_PATTERNS):
        return False
    return any(fnmatchcase(name, p) for p in SECRET_PATTERNS)
