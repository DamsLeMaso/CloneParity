"""Verify the current working changes on a private checkout without committing.

This is evidence about a working snapshot, not an attestation of a future
commit or an operating-system sandbox.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
import time
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from . import __version__
from .engine import BASE_ENV, UsageError
from .gitutil import changed_paths, git, gitlinks, head_commit, remove_tree, repo_root, uses_lfs, without_git_locals
from .process import run_command
from .report import clean_text
from .secretscan import MAX_SCAN_BYTES, is_secret_name, scan_bytes, secret_env_values
from .workspace import is_link

MAX_FILES = 10000
CHUNK = 1024 * 1024
# A run-local reuse check must not hash an arbitrarily large checkout.
REUSE_MAX_BYTES = 2 * 1024 ** 3
REUSE_MAX_ENTRIES = 100000
RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    prefix + str(i) for prefix in ("COM", "LPT") for i in range(1, 10)
}


@dataclass(frozen=True)
class Entry:
    path: str
    kind: str
    size: int = 0
    digest: str = ""
    executable: bool = False


@dataclass(frozen=True)
class Snapshot:
    head: str
    entries: tuple[Entry, ...]
    index_digest: str

    @property
    def fingerprint(self):
        data = [self.head, [[e.path, e.kind, e.size, e.digest, e.executable] for e in self.entries]]
        return hashlib.sha256(json.dumps(data, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def _relative(value):
    parts = value.split("/")
    if (not value or any(not part or part in {".", ".."} or part.lower() == ".git"
                         or part.rstrip(" .").split(".", 1)[0].upper() in RESERVED
                         or part.endswith((" ", "."))
                         or any(c in part for c in '\\:*?"<>|')
                         or any(ord(c) < 32 or ord(c) == 127 or c == "\ufffd" for c in part)
                         for part in parts)
            or PurePosixPath(value).is_absolute()):
        raise UsageError("snapshot contains an unsafe or unsupported Git path")
    return parts


def _path(root, relative):
    current = root
    for part in _relative(relative):
        if current.exists() and not current.is_dir():
            raise UsageError("file/directory transition is not supported by proof snapshots")
        current = current / part
        if is_link(current):
            raise UsageError("snapshot contains a symlink or junction: " + clean_text(relative))
    return current


def _file_info(path, relative, budget, check_secrets=True):
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode):
            raise UsageError("snapshot requires regular files: " + clean_text(relative))
        if before.st_size > budget:
            raise UsageError("snapshot exceeds the byte limit; review changes or raise --max-mib")
        if check_secrets and any(is_secret_name(part) for part in _relative(relative)):
            raise UsageError("snapshot withheld a possible secret: " + clean_text(relative))
        h = hashlib.sha256()
        total = 0
        with path.open("rb") as f:
            first = f.read(min(MAX_SCAN_BYTES, budget + 1))
            if check_secrets and (scan_bytes(first) or any(
                    value.encode("utf-8") in first for value in secret_env_values())):
                raise UsageError("snapshot withheld possible secret contents: " + clean_text(relative))
            total = len(first)
            h.update(first)
            while True:
                block = f.read(CHUNK)
                if not block:
                    break
                total += len(block)
                if total > budget:
                    raise UsageError("snapshot exceeds the byte limit")
                h.update(block)
        after = path.lstat()
        stamp = lambda st: (st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino, st.st_mode)
        if (stamp(before) != stamp(after) or total != before.st_size or is_link(path)):
            raise UsageError("a working file changed while being captured: " + clean_text(relative))
        executable = os.name != "nt" and bool(before.st_mode & stat.S_IXUSR)
        return total, h.hexdigest(), executable
    except OSError as exc:
        raise UsageError("cannot read snapshot file: " + clean_text(relative)) from exc


def _capture(root, limit):
    commit = head_commit(root)
    if gitlinks(root) or uses_lfs(root):
        raise UsageError("proof snapshots do not yet support repositories with submodules or Git LFS")
    staged = git(["ls-files", "--stage", "-z"], root)
    for row in staged.split("\0"):
        if row:
            meta = row.split("\t", 1)[0].split()
            if len(meta) != 3 or meta[0] == "160000" or meta[2] != "0":
                raise UsageError("proof requires a resolved index without submodules")
    for row in git(["ls-files", "-v", "-z"], root).split("\0"):
        if row and (row[0] == "S" or row[0].islower()):
            raise UsageError("proof does not support sparse or assume-unchanged index entries")
    modified = {path for _, path in changed_paths(root)}
    untracked = {path for path in git(["ls-files", "--others", "--exclude-standard", "-z"], root).split("\0") if path}
    paths = sorted(modified | untracked)
    if len(paths) > MAX_FILES:
        raise UsageError("proof snapshot exceeds the 10000 changed-path limit")
    if os.name == "nt" and len({path.casefold() for path in paths}) != len(paths):
        raise UsageError("case-colliding changed paths cannot be represented safely")
    entries = []
    remaining = limit
    for relative in paths:
        path = _path(root, relative)
        try:
            path.lstat()
        except FileNotFoundError:
            if relative in untracked:
                raise UsageError("untracked file disappeared during capture")
            entries.append(Entry(relative, "deleted"))
            continue
        size, digest, executable = _file_info(path, relative, remaining)
        entries.append(Entry(relative, "untracked" if relative in untracked else "changed",
                             size, digest, executable))
        remaining -= size
    if head_commit(root) != commit or git(["ls-files", "--stage", "-z"], root) != staged:
        raise UsageError("HEAD or index changed during snapshot capture")
    return Snapshot(commit, tuple(entries), hashlib.sha256(staged.encode("utf-8")).hexdigest())


def _private_seed(root, work, commit):
    seed = work / "seed.git"
    # --no-local prevents sharing objects or alternates with the source.
    git(["clone", "--quiet", "--bare", "--no-local", str(root), str(seed)], work)
    git(["fetch", "--quiet", str(root), "HEAD"], seed)
    git(["update-ref", "refs/heads/cloneparity-proof", commit], seed)
    git(["remote", "remove", "origin"], seed, check=False)
    return seed


def _checkout(seed, dest, commit):
    # Independent objects per experiment; a baseline cannot mutate the next
    # candidate via a shared object directory.
    git(["clone", "--quiet", "--no-local", "--no-checkout", "--branch", "cloneparity-proof",
         str(seed), str(dest)], seed.parent)
    git(["checkout", "--quiet", "--detach", commit], dest)
    git(["remote", "remove", "origin"], dest)


def _reuse_fingerprint(root):
    """Fingerprint a disposable checkout, including its private Git directory.

    Only reuse an unchanged regular tree. Refuse links, hardlinks, special
    files, reparse points, unstable reads and oversized trees. This is a
    conservative optimization for trusted commands, not a sandbox.
    """
    digest = hashlib.sha256()
    remaining = REUSE_MAX_BYTES
    count = 0

    def stamp(st):
        return (st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns,
                st.st_ino, st.st_dev, st.st_nlink, getattr(st, "st_file_attributes", 0))

    def visit(path, relative):
        nonlocal remaining, count
        count += 1
        if count > REUSE_MAX_ENTRIES:
            raise ValueError("reuse entry limit")
        before = path.lstat()
        if stat.S_ISLNK(before.st_mode) or getattr(before, "st_file_attributes", 0) & 0x400:
            raise ValueError("linked checkout entry")
        digest.update(json.dumps([relative, stamp(before)], ensure_ascii=True,
                                 separators=(",", ":")).encode() + b"\0")
        if stat.S_ISDIR(before.st_mode):
            with os.scandir(path) as entries:
                names = []
                for entry in entries:
                    if count + len(names) >= REUSE_MAX_ENTRIES:
                        raise ValueError("reuse entry limit")
                    names.append(entry.name)
            for name in sorted(names):
                visit(path / name, relative + "/" + name)
        elif stat.S_ISREG(before.st_mode) and before.st_nlink == 1:
            if before.st_size > remaining:
                raise ValueError("reuse byte limit")
            h = hashlib.sha256()
            size = 0
            with path.open("rb") as stream:
                if stamp(os.fstat(stream.fileno())) != stamp(before):
                    raise ValueError("checkout file changed")
                while True:
                    block = stream.read(CHUNK)
                    if not block:
                        break
                    size += len(block)
                    if size > before.st_size:
                        raise ValueError("checkout file changed")
                    h.update(block)
                if stamp(os.fstat(stream.fileno())) != stamp(before):
                    raise ValueError("checkout file changed")
            if size != before.st_size:
                raise ValueError("checkout file changed")
            remaining -= size
            digest.update(h.digest())
        else:
            raise ValueError("unsupported checkout entry")
        if stamp(path.lstat()) != stamp(before):
            raise ValueError("checkout changed during fingerprint")

    try:
        visit(root, "")
    except (OSError, ValueError, RecursionError):
        return None
    return digest.hexdigest()


def _overlay(root, dest, snapshot):
    # File/directory transitions, links and special files fail closed.
    for e in snapshot.entries:
        target = _path(dest, e.path)
        if target.exists() and not target.is_file():
            raise UsageError("proof cannot replace a non-file checkout entry")
        if e.kind == "deleted":
            if target.exists():
                target.unlink()
            continue
        src = _path(root, e.path)
        if _file_info(src, e.path, e.size) != (e.size, e.digest, e.executable):
            raise UsageError("working file changed before copying: " + clean_text(e.path))
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target, follow_symlinks=False)
        if is_link(target) or _file_info(target, e.path, e.size) != (e.size, e.digest, e.executable):
            raise UsageError("snapshot copy verification failed: " + clean_text(e.path))


def _execute(command, setup, cwd, env, timeout, log_dir):
    start = time.monotonic()
    env = dict(env)
    if os.name != "nt":
        env["PWD"] = str(cwd)
    phase = "command"
    if setup:
        phase = "setup"
        result = run_command(setup, cwd, env, timeout, log_dir / "setup.log", 8)
        if result.passed:
            phase = "command"
    if phase == "command":
        result = run_command(command, cwd, env, timeout, log_dir / "command.log", 8)
    # A setup failure means the requested test did not run. Do not compare
    # infrastructure/setup failures with actual command failures.
    status = "passed" if result.passed else (
        "inconclusive" if phase == "setup" or result.timed_out or result.error
        or result.returncode is None else "failed")
    return {"status": status, "phase": phase, "exit_code": result.returncode,
            "timed_out": result.timed_out, "duration_seconds": round(time.monotonic() - start, 3),
            "error": clean_text(result.error), "output_tail": clean_text(result.output_tail)}


def _timed(timings, key, fn, *args):
    start = time.monotonic()
    try:
        return fn(*args)
    finally:
        timings[key] += time.monotonic() - start


def prove(args, command, setup):
    started = time.monotonic()
    timings = dict.fromkeys(("capture", "seed", "checkout", "overlay", "execution",
                            "revalidation", "reuse_check", "cleanup"), 0.0)
    root = repo_root(args.repo)
    if not 1 <= args.max_mib <= 8192:
        raise UsageError("--max-mib must be between 1 and 8192")
    if not 1 <= args.repeat <= 3:
        raise UsageError("--repeat must be between 1 and 3")
    limit = args.max_mib * 1024 * 1024
    snapshot = _timed(timings, "capture", _capture, root, limit)
    env = without_git_locals(dict(os.environ))
    if args.isolate_env:
        allowed = {name.upper() for name in BASE_ENV}
        env = {k: v for k, v in env.items() if k.upper() in allowed}
    for key in list(env):
        if key.upper() in {"PWD", "OLDPWD"}:
            env.pop(key)
    env["CLONEPARITY"] = "1"
    needle = os.path.normcase(str(root)).replace("\\", "/").rstrip("/") + "/"
    leaks = sorted(k for k, v in env.items()
                   if needle in os.path.normcase(v).replace("\\", "/")
                   or os.path.normcase(v).replace("\\", "/") == needle[:-1])
    data = {"proof_schema": 1, "cloneparity_version": __version__,
            "created_utc": datetime.now(timezone.utc).isoformat(), "source_head": snapshot.head,
            "snapshot_sha256": snapshot.fingerprint, "command": command, "setup": setup,
            "captured_files": [{"path": e.path, "kind": e.kind, "bytes": e.size}
                               for e in snapshot.entries],
            "captured_bytes": sum(e.size for e in snapshot.entries),
            "snapshot_status": "planned", "source_unchanged": None, "candidate_runs": [],
            "head_runs": [], "comparison": None, "repeat": args.repeat,
            "isolate_env": args.isolate_env, "environment_names_pointing_into_source": leaks,
            "checkout_reuse": {"enabled": args.reuse_checkout, "created": 0,
                               "reused": 0, "rejected": 0},
            "cleanup_ok": None,
            "limitations": [
                "Unsigned report of a working snapshot, not a certificate or proof of a future Git commit.",
                "Starts from HEAD plus regular changed and non-ignored untracked files; ignored untracked state is not copied.",
                "Git filters, line endings and staged vs unstaged content can differ from a future commit.",
                "Trusted commands can access the host, original repository, network, global tools and services.",
                "Secret detection is heuristic; review reports before sharing.",
                "Source check compares HEAD, index entries and captured working changes, not all host state.",
                "No automatic test coverage or flakiness guarantee."]}
    if args.reuse_checkout:
        data["limitations"].append(
            "Repeated runs may reuse an unchanged checkout; they are not independent fresh clones. "
            "Reuse checks regular file bytes and metadata, not external state or every filesystem attribute.")
    def finish_timing():
        data["timing_seconds"] = {key: round(value, 6) for key, value in timings.items()}
        data["timing_seconds"]["total"] = round(time.monotonic() - started, 6)

    if args.expect_snapshot is not None:
        expected = args.expect_snapshot.lower()
        if len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected):
            raise UsageError("--expect-snapshot requires a 64-digit SHA-256")
        data["expected_snapshot_matches"] = expected == snapshot.fingerprint
        if not data["expected_snapshot_matches"]:
            data["snapshot_status"] = "stale_evidence"
            finish_timing()
            return data, 2
    if args.plan:
        finish_timing()
        return data, 0
    work = Path(tempfile.mkdtemp(prefix="cp-proof-")).resolve()
    if work.is_relative_to(root):
        work.rmdir()
        raise UsageError("temporary proof directory must be outside the repository")
    try:
        seed = _timed(timings, "seed", _private_seed, root, work, snapshot.head)
        stats = data["checkout_reuse"]
        for label in (["candidate", "head"] if args.against_head else ["candidate"]):
            dest = None
            fingerprint = None
            for i in range(args.repeat):
                reused = False
                if dest is not None:
                    if (fingerprint is not None and
                            _timed(timings, "reuse_check", _reuse_fingerprint, dest) == fingerprint):
                        reused = True
                        stats["reused"] += 1
                    else:
                        stats["rejected"] += 1
                        if not _timed(timings, "cleanup", remove_tree, dest):
                            raise UsageError("could not remove a disposable proof checkout")
                        dest = None
                        fingerprint = None
                if dest is None:
                    dest = work / f"{label}-{i + 1}"
                    _timed(timings, "checkout", _checkout, seed, dest, snapshot.head)
                    stats["created"] += 1
                    if label == "candidate":
                        _timed(timings, "overlay", _overlay, root, dest, snapshot)
                    if args.reuse_checkout and i + 1 < args.repeat:
                        fingerprint = _timed(timings, "reuse_check", _reuse_fingerprint, dest)
                if _timed(timings, "revalidation", _capture, root, limit) != snapshot:
                    data["snapshot_status"] = "source_changed"
                    data["source_unchanged"] = False
                    return data, 2
                log_dir = work / f"log-{label}-{i + 1}"
                log_dir.mkdir()
                outcome = _timed(timings, "execution", _execute,
                                 command, setup, dest, env, args.timeout, log_dir)
                outcome["checkout_reused"] = reused
                data["candidate_runs" if label == "candidate" else "head_runs"].append(outcome)
                # Revalidate working bytes and staging after every command.
                try:
                    stable = _timed(timings, "revalidation", _capture, root, limit) == snapshot
                except (UsageError, OSError):
                    stable = False
                if not stable:
                    data["snapshot_status"] = "source_changed"
                    data["source_unchanged"] = False
                    return data, 2
                # Never reuse after an execution failure of uncertain origin.
                # A normal nonzero test exit is eligible if the tree is unchanged.
                if (not args.reuse_checkout or i + 1 == args.repeat
                        or outcome["status"] == "inconclusive"):
                    if not _timed(timings, "cleanup", remove_tree, dest):
                        raise UsageError("could not remove a disposable proof checkout")
                    dest = None
                    fingerprint = None
        data["source_unchanged"] = True
        def combined(runs):
            values = {r["status"] for r in runs}
            return next(iter(values)) if len(values) == 1 else "inconclusive"
        status = combined(data["candidate_runs"])
        data["snapshot_status"] = status
        if data["head_runs"]:
            head_status = combined(data["head_runs"])
            data["comparison"] = {
                ("passed", "failed"): "observed_improvement",
                ("failed", "passed"): "observed_regression",
                ("passed", "passed"): "both_passed",
                ("failed", "failed"): "both_failed",
            }.get((status, head_status), "inconclusive")
            if head_status == "inconclusive":
                return data, 2
        return data, {"passed": 0, "failed": 1, "inconclusive": 2}[status]
    finally:
        try:
            data["cleanup_ok"] = _timed(timings, "cleanup", remove_tree, work)
            if not data["cleanup_ok"]:
                data["cleanup_warning"] = "Could not fully remove the private proof directory; inspect temporary files."
        finally:
            finish_timing()
