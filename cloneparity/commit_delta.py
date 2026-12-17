"""Read the committed delta without rename heuristics or replacement objects."""
from __future__ import annotations

import os
import re
import subprocess

MAX_DELTA_BYTES = 8 * 1024 * 1024
MAX_CHANGES = 10000
OID = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")


class DeltaError(ValueError):
    pass


def parse_delta(raw):
    if len(raw) > MAX_DELTA_BYTES:
        raise DeltaError("commit delta exceeds byte budget")
    if not raw:
        return []
    if not raw.endswith(b"\0"):
        raise DeltaError("truncated raw delta")
    parts = raw[:-1].split(b"\0")
    if len(parts) % 2 or len(parts) // 2 > MAX_CHANGES:
        raise DeltaError("unsupported delta record count")
    result, seen = [], set()
    for i in range(0, len(parts), 2):
        fields = parts[i].split()
        if len(fields) != 5 or not fields[0].startswith(b":"):
            raise DeltaError("malformed raw delta")
        old, new, before, after, status = fields
        if status not in {b"A", b"D", b"M", b"T"}:
            raise DeltaError("unsupported delta status")
        if old[1:] not in {b"000000", b"100644", b"100755"} or new not in {b"000000", b"100644", b"100755"}:
            raise DeltaError("changed symlink, submodule or unsupported file mode")
        if not OID.fullmatch(before.decode("ascii")) or not OID.fullmatch(after.decode("ascii")):
            raise DeltaError("invalid delta object ID")
        path = parts[i+1].decode("utf-8", errors="strict")
        if (not path or path in seen or len(path) > 4096 or
                any(not p or p in {".", ".."} or p.casefold() == ".git" for p in path.split("/"))
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in path)):
            raise DeltaError("unsupported delta path")
        seen.add(path)
        result.append((path, "deleted" if status == b"D" else "changed"))
    return sorted(result)


def _run(root, env, args, check=True):
    env = dict(env, GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1",
               GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    # Read a bounded output stream rather than allocating unbounded diff output.
    with subprocess.Popen(["git", *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            raw = proc.stdout.read(MAX_DELTA_BYTES + 1)
            if len(raw) > MAX_DELTA_BYTES:
                raise DeltaError("Git output exceeds byte budget")
            code = proc.wait(timeout=30)
        except BaseException:
            proc.kill()
            proc.wait()
            raise
    if check and code:
        raise DeltaError("Git could not establish the requested commit evidence")
    return code, raw


def committed_delta(root, env, base, candidate):
    if not OID.fullmatch(base) or not OID.fullmatch(candidate):
        raise DeltaError("full Git object IDs are required")
    # Replacement objects and grafts change the interpretation of a commit ID.
    _, replacements = _run(root, env, ["for-each-ref", "--format=%(refname)", "refs/replace/"])
    if replacements:
        raise DeltaError("replacement refs are unsupported")
    _, graft = _run(root, env, ["rev-parse", "--git-path", "info/grafts"])
    from pathlib import Path
    graft_path = Path(os.fsdecode(graft.rstrip(b"\r\n")))
    if not graft_path.is_absolute():
        graft_path = Path(root) / graft_path
    if graft_path.exists():
        raise DeltaError("Git grafts are unsupported")
    for oid in (base, candidate):
        _, kind = _run(root, env, ["cat-file", "-t", oid])
        if kind.strip() != b"commit":
            raise DeltaError("reviewed IDs must refer to commits")
    rc, _ = _run(root, env, ["merge-base", "--is-ancestor", base, candidate], check=False)
    if rc:
        raise DeltaError("approved base is not a proven ancestor; fetch complete history or rebase")
    _, raw = _run(root, env, ["diff", "--raw", "--no-abbrev", "--no-renames",
                             "--no-ext-diff", "--no-textconv", "-z", base, candidate, "--"])
    return parse_delta(raw)
