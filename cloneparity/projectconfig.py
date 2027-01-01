"""Explicit, reusable project configuration and optional agent guidance."""
from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path

from .engine import UsageError
from .secretscan import scan_bytes, secret_env_values
from .workspace import is_link
from .gitutil import stat_change_ns

CONFIG_NAME = "cloneparity.json"
CONFIG_LIMIT = 65536
GUIDE_LIMIT = 1024 * 1024
START = "<!-- cloneparity:begin -->"
END = "<!-- cloneparity:end -->"
GUIDANCE = """<!-- cloneparity:begin -->
## CloneParity completion check

For code changes, inspect the repository's trusted CloneParity configuration.
Run the normal project tests as well as cloneparity run before reporting
fresh-checkout reproducibility. Use cloneparity run --plan to review the
configured command without executing it. If CloneParity is unavailable, or
a command cannot run, report that verification is missing instead of assuming
success. A nonzero exit is not an acceptance pass. Exit 2 can mean a clean
HEAD passed but uncommitted changes remain, or that evidence is inconclusive.

Do not commit, push, discard files, copy secrets, change permissions, or
apply suggested fixes without the user's authorization. If the user has not
authorized committing, test the actual working tree normally and explicitly
distinguish that result from the fresh-HEAD result. If available, cloneparity prove
checks a working snapshot without requiring a commit; use --against-head when
comparing a change with its previous state. Do not equate that with committed
HEAD or a future clone. Run this only for relevant
code changes, not for every conversation. Review all commands before execution.
CloneParity isolates Git state, not the operating system.
<!-- cloneparity:end -->"""


def _regular(path: Path):
    try:
        if is_link(path):
            raise UsageError(f"refusing linked file: {path.name}")
        st = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1
            or getattr(st, "st_file_attributes", 0) & 0x400):
        raise UsageError(f"not a regular file: {path.name}")
    return st


def _read(path: Path, limit: int):
    st = _regular(path)
    if st is None:
        return None
    if st.st_size > limit:
        raise UsageError(f"file is too large: {path.name}")
    before_change = stat_change_ns(st, path=path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise UsageError(f"cannot read safely: {path.name}") from exc
    try:
        opened = os.fstat(fd)
        if ((opened.st_dev, opened.st_ino) != (st.st_dev, st.st_ino)
                or not stat.S_ISREG(opened.st_mode) or opened.st_size != st.st_size
                or opened.st_nlink != 1
                or getattr(opened, "st_file_attributes", 0) & 0x400):
            raise UsageError(f"{path.name} changed while reading")
        chunks = []
        remaining = limit + 1
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        after = os.fstat(fd)
        after_change = stat_change_ns(after, fd=fd)
    finally:
        os.close(fd)
    stamp = lambda s, change: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, change, s.st_mode)
    if len(data) > limit:
        raise UsageError(f"file is too large: {path.name}")
    if len(data) != st.st_size or stamp(st, before_change) != stamp(after, after_change):
        raise UsageError(f"{path.name} changed while reading")
    return data


def _valid_command(value):
    if isinstance(value, str):
        return bool(value.strip()) and "\0" not in value
    return (isinstance(value, list) and bool(value)
            and all(isinstance(item, str) and "\0" not in item for item in value)
            and bool(value[0].strip()))


def _validate(data):
    if (not isinstance(data, dict) or type(data.get("schema")) is not int
            or data["schema"] != 1 or not {"schema", "command"} <= data.keys()
            or data.keys() - {"schema", "command", "setup"}):
        raise UsageError("cloneparity.json requires schema 1, command, and optional setup only")
    if not _valid_command(data["command"]):
        raise UsageError("cloneparity.json command must be a nonempty string or array of arguments")
    setup = data.get("setup")
    if setup is not None and (not isinstance(setup, str) or not _valid_command(setup)):
        raise UsageError("cloneparity.json setup must be a nonempty shell string or null")
    return {"schema": 1, "command": data["command"], "setup": setup}


def _credential_check(data):
    # Heuristic only. Never put credentials in project configuration.
    raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
    commands = data["command"] if isinstance(data["command"], list) else [data["command"]]
    text = "\n".join(commands + [data.get("setup") or ""])
    if (len(raw) > CONFIG_LIMIT - 1024
            or scan_bytes(text.encode("utf-8"))
            or any(value in text for value in secret_env_values())):
        raise UsageError("configuration is too large or contains possible credentials; use environment variables")


def load_config(root: Path):
    raw = _read(root / CONFIG_NAME, CONFIG_LIMIT)
    if raw is None:
        return None
    try:
        data = _validate(json.loads(raw.decode("utf-8")))
    except (UnicodeError, ValueError, RecursionError):
        raise UsageError("invalid cloneparity.json; review the file or specify an explicit command") from None
    _credential_check(data)
    return data


def initialize(root: Path, command, setup, preview=False):
    data = _validate({"schema": 1, "command": command, "setup": setup})
    _credential_check(data)
    payload = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    path = root / CONFIG_NAME
    if not preview:
        if _regular(path) is not None:
            raise UsageError("cloneparity.json already exists; edit it explicitly, never overwritten by init")
        try:
            with path.open("xb") as f:
                f.write(payload)
        except FileExistsError:
            raise UsageError("cloneparity.json already exists; no overwrite performed") from None
    return {"configuration": data, "written": not preview, "path": CONFIG_NAME}


def _guide_plan(root: Path, targets):
    plan = []
    for name in targets:
        p = root / name
        raw = _read(p, GUIDE_LIMIT)
        if raw is not None:
            try:
                raw.decode("utf-8-sig")
            except UnicodeError:
                raise UsageError(f"{name} must be UTF-8; not modified") from None
        existing = raw or b""
        starts, ends = existing.count(START.encode()), existing.count(END.encode())
        if starts or ends:
            if starts != 1 or ends != 1 or existing.index(START.encode()) > existing.index(END.encode()):
                raise UsageError(f"malformed CloneParity markers in {name}; not modified")
            plan.append((p, raw, None))
            continue
        nl = b"\r\n" if b"\r\n" in existing else b"\n"
        addition = GUIDANCE.replace("\n", nl.decode()).encode("utf-8") + nl
        payload = existing + (nl + nl if existing else b"") + addition
        if len(payload) > GUIDE_LIMIT:
            raise UsageError(f"{name} would exceed the guidance size limit; not modified")
        if raw is not None and _regular(p).st_nlink != 1:
            raise UsageError(f"{name} is hard-linked; not modified")
        plan.append((p, raw, payload))
    return plan


def install_guidance(root: Path, targets, apply=False):
    plan = _guide_plan(root, targets)
    changes = []
    for path, old, new in plan:
        if new is None:
            changes.append({"path": path.name, "status": "already_present"})
            continue
        if not apply:
            changes.append({"path": path.name, "status": "would_install"})
            continue
        if _read(path, GUIDE_LIMIT) != old:
            raise UsageError(f"{path.name} changed during installation; review before retrying")
        if old is None:
            try:
                with path.open("xb") as f:
                    f.write(new)
            except FileExistsError:
                raise UsageError(f"{path.name} appeared during installation; not overwritten") from None
        else:
            st = _regular(path)
            if st is None or st.st_nlink != 1:
                raise UsageError(f"{path.name} is missing or hard-linked; not modified")
            fd, tmp = tempfile.mkstemp(prefix=".cloneparity-guide-", dir=root)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(new)
                os.chmod(tmp, stat.S_IMODE(st.st_mode))
                if _read(path, GUIDE_LIMIT) != old:
                    raise UsageError(f"{path.name} changed during installation; not overwritten")
                os.replace(tmp, path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
        changes.append({"path": path.name, "status": "installed"})
    return {"files": changes, "guidance": GUIDANCE, "applied": apply,
            "note": "Repository instructions, not mandatory runtime hooks. Review before sharing."}
