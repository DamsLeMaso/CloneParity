"""Verify the current working changes on a private checkout without committing.

This is evidence about a working snapshot, not an attestation of a future
commit or an operating-system sandbox.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import stat
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from . import __version__
from .engine import BASE_ENV, UsageError
from .gitutil import GitError, changed_paths, git, gitlinks, head_commit, remove_tree, repo_root, uses_lfs, without_git_locals, stat_change_ns
from .process import run_command
from .report import clean_text
from .secretscan import MAX_SCAN_BYTES, is_secret_name, scan_bytes, secret_env_values
from .workspace import is_link

MAX_FILES = 10000
CHUNK = 1024 * 1024
# A run-local reuse check must not hash an arbitrarily large checkout.
REUSE_MAX_BYTES = 2 * 1024 ** 3
REUSE_MAX_ENTRIES = 100000
REUSE_SCAN_SECONDS = 2.0
REUSE_TOTAL_SECONDS = 4.0
RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    prefix + str(i) for prefix in ("COM", "LPT") for i in (*range(1, 10), "¹", "²", "³")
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
                         or part.split(".", 1)[0].rstrip(" ").upper() in RESERVED
                         or part.endswith((" ", "."))
                         or any(0xD800 <= ord(c) <= 0xDFFF for c in part)
                         or any(c in part for c in '\\:*?"<>|')
                         or any(ord(c) < 32 or ord(c) == 127 or c == "\ufffd" for c in part)
                         for part in parts)
            or PurePosixPath(value).is_absolute()):
        raise UsageError("snapshot contains an unsafe or unsupported Git path")
    return parts


def _path(root, relative, parts=None):
    parts = _relative(relative) if parts is None else parts
    current = root
    try:
        root_stat = os.stat(current)
    except FileNotFoundError:
        root_stat = None
    if root_stat is not None and not stat.S_ISDIR(root_stat.st_mode):
        raise UsageError("file/directory transition is not supported by proof snapshots")
    for index, part in enumerate(parts):
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
            raise UsageError("snapshot contains a symlink or junction: " + clean_text(relative))
        if index + 1 < len(parts) and not stat.S_ISDIR(st.st_mode):
            raise UsageError("file/directory transition is not supported by proof snapshots")
    return current


def _file_stamp(st, change):
    return (st.st_size, st.st_mtime_ns, change, st.st_ino, st.st_mode, st.st_dev)


def _handle_stamp(st, change):
    # Windows fstat may omit identity fields exposed by lstat.
    if os.name == "nt":
        return (stat.S_IFMT(st.st_mode), st.st_size, st.st_mtime_ns, change)
    return _file_stamp(st, change)


def _file_info(path, relative, budget, check_secrets=True, *, before=None, parts=None,
               secret_bytes=None):
    try:
        parts = _relative(relative) if parts is None else parts
        if before is None:
            before = path.lstat()
        if not stat.S_ISREG(before.st_mode):
            raise UsageError("snapshot requires regular files: " + clean_text(relative))
        if before.st_size > budget:
            raise UsageError("snapshot exceeds the byte limit; review changes or raise --max-mib")
        if check_secrets and any(is_secret_name(part) for part in parts):
            raise UsageError("snapshot withheld a possible secret: " + clean_text(relative))
        if check_secrets and secret_bytes is None:
            secret_bytes = tuple(value.encode("utf-8") for value in secret_env_values())
        before_change = stat_change_ns(before, path=path)
        before_stamp = _handle_stamp(before, before_change)
        h = hashlib.sha256()
        with path.open("rb") as f:
            fd = f.fileno()
            opened = os.fstat(fd)
            if _handle_stamp(opened, stat_change_ns(opened, fd=fd)) != before_stamp:
                raise UsageError("a working file changed while being captured: " + clean_text(relative))
            first = f.read(min(MAX_SCAN_BYTES, budget + 1))
            if check_secrets and (scan_bytes(first) or any(value in first for value in secret_bytes)):
                raise UsageError("snapshot withheld possible secret contents: " + clean_text(relative))
            total = len(first)
            if total > budget:
                raise UsageError("snapshot exceeds the byte limit")
            h.update(first)
            while True:
                # Read at most one byte beyond the remaining budget.
                block = f.read(min(CHUNK, max(1, budget - total + 1)))
                if not block:
                    break
                total += len(block)
                if total > budget:
                    raise UsageError("snapshot exceeds the byte limit")
                h.update(block)
            after_handle = os.fstat(fd)
            if _handle_stamp(after_handle, stat_change_ns(after_handle, fd=fd)) != before_stamp:
                raise UsageError("a working file changed while being captured: " + clean_text(relative))
        after = path.lstat()
        after_change = stat_change_ns(after, path=path)
        if (_file_stamp(before, before_change) != _file_stamp(after, after_change)
                or total != before.st_size
                or stat.S_ISLNK(after.st_mode)
                or getattr(after, "st_file_attributes", 0) & 0x400):
            raise UsageError("a working file changed while being captured: " + clean_text(relative))
        executable = os.name != "nt" and bool(before.st_mode & stat.S_IXUSR)
        return total, h.hexdigest(), executable
    except OSError as exc:
        raise UsageError("cannot read snapshot file: " + clean_text(relative)) from exc


def _checked_index(root, include_untracked=False):
    """Read stages and visibility flags together; preserve the stage-only digest."""
    args = ["ls-files", "--stage", "-v", "-z"]
    if include_untracked:
        args.extend(["--others", "--exclude-standard"])
    raw = git(args, root)
    if raw and not raw.endswith("\0"):
        raise UsageError("proof received an incomplete index listing")
    rows = raw[:-1].split("\0") if raw else []
    untracked = set()
    staged = []
    seen_paths = set()
    for row in rows:
        if not row:
            raise UsageError("proof received an empty index record")
        if include_untracked and row.startswith("? "):
            path = row[2:]
            if not path:
                raise UsageError("proof received an empty untracked path")
            untracked.add(path)
            continue
        if row[0] == "S" or row[0].islower():
            raise UsageError("proof does not support sparse or assume-unchanged index entries")
        if len(row) < 3 or row[:2] != "H ":
            raise UsageError("proof requires a resolved index without submodules")
        entry = row[2:]
        header, separator, path = entry.partition("\t")
        meta = header.split()
        if (not separator or not path or len(meta) != 3
                or meta[0] not in {"100644", "100755", "120000"}
                or len(meta[1]) not in (40, 64)
                or any(c not in "0123456789abcdef" for c in meta[1])
                or meta[2] != "0"):
            raise UsageError("proof requires a resolved index without submodules")
        if path in seen_paths:
            raise UsageError("proof index contains duplicate paths")
        seen_paths.add(path)
        staged.append(entry)
    digest_input = "\0".join(staged) + ("\0" if staged else "")
    return (digest_input, untracked) if include_untracked else digest_input


def _check_case_collisions(paths):
    """Reject aliases of directory prefixes as well as complete paths."""
    seen = {}
    for path in paths:
        parts = path.split("/")
        for i in range(1, len(parts) + 1):
            prefix = "/".join(parts[:i])
            previous = seen.setdefault(prefix.casefold(), prefix)
            if previous != prefix:
                raise UsageError("case-colliding changed paths cannot be represented safely")


def _reject_replace_refs(root):
    # Replacement objects are not transferred by the private seed clone.
    # A stable HEAD SHA alone therefore does not establish tree parity.
    if git(["for-each-ref", "--count=1", "--format=%(refname)", "refs/replace/"], root).strip():
        raise UsageError("proof does not support Git replacement refs")


def _capture(root, limit):
    # Read-only inspections are independent; run them together so starting
    # Git once per question does not serialize snapshot capture.
    with ThreadPoolExecutor(6) as pool:
        replace_future = pool.submit(_reject_replace_refs, root)
        commit_future = pool.submit(head_commit, root)
        links_future = pool.submit(gitlinks, root)
        lfs_future = pool.submit(uses_lfs, root)
        index_future = pool.submit(_checked_index, root, include_untracked=True)
        changed_future = pool.submit(changed_paths, root)
        replace_future.result()
        commit = commit_future.result()
        if links_future.result() or lfs_future.result():
            raise UsageError("proof snapshots do not yet support repositories with submodules or Git LFS")
        staged, untracked = index_future.result()
        modified = {path for _, path in changed_future.result()}
    paths = modified | untracked
    if len(paths) > MAX_FILES:
        raise UsageError("proof snapshot exceeds the 10000 changed-path limit")
    paths = sorted(paths)
    if os.name == "nt":
        _check_case_collisions(paths)
    entries = []
    remaining = limit
    secret_bytes = None
    for relative in paths:
        parts = _relative(relative)
        try:
            path = _path(root, relative, parts)
            before = path.lstat()
        except FileNotFoundError:
            if relative in untracked:
                raise UsageError("untracked file disappeared during capture")
            entries.append(Entry(relative, "deleted"))
            continue
        except OSError as exc:
            raise UsageError("cannot inspect snapshot file: " + clean_text(relative)) from exc
        if secret_bytes is None:
            secret_bytes = tuple(value.encode("utf-8") for value in secret_env_values())
        size, digest, executable = _file_info(
            path, relative, remaining, before=before, parts=parts, secret_bytes=secret_bytes)
        entries.append(Entry(relative, "untracked" if relative in untracked else "changed",
                             size, digest, executable))
        remaining -= size
    # Check HEAD again after reading the index: it can move during that scan.
    with ThreadPoolExecutor(1) as pool:
        replace_future = pool.submit(_reject_replace_refs, root)
        if head_commit(root) != commit or _checked_index(root) != staged or head_commit(root) != commit:
            raise UsageError("HEAD or index changed during snapshot capture")
        replace_future.result()
    return Snapshot(commit, tuple(entries), hashlib.sha256(staged.encode("utf-8")).hexdigest())

def _private_seed(root, work, commit):
    seed = work / "seed.git"
    # --no-local prevents sharing objects or alternates with the source.
    git(["clone", "--quiet", "--bare", "--no-local", str(root), str(seed)], work)
    # The clone normally already contains the exact requested HEAD. Fetch
    # only when its HEAD differs (e.g. a detached linked worktree).
    if git(["rev-parse", "--verify", "--quiet", "HEAD"], seed, check=False).strip() != commit:
        git(["fetch", "--quiet", str(root), "HEAD"], seed)
    git(["update-ref", "refs/heads/cloneparity-proof", commit], seed)
    git(["remote", "remove", "origin"], seed)
    return seed


def _checkout(seed, dest, commit):
    # Independent objects per experiment; a baseline cannot mutate the next
    # candidate via a shared object directory.
    git(["clone", "--quiet", "--no-local", "--no-checkout", "--branch", "cloneparity-proof",
         str(seed), str(dest)], seed.parent)
    git(["checkout", "--quiet", "--detach", commit], dest)
    git(["remote", "remove", "origin"], dest)


def _copy_checkout_objects(seed, dest, commit):
    """Create an independent repository without repacking the private seed.

    Git's local clone transport is disabled for shallow repositories. Copying
    the private object directory and shallow boundary avoids that transport.
    No hardlinks or external alternate object stores are used.
    """
    objects = seed / "objects"
    if is_link(objects) or not objects.is_dir():
        raise ValueError("unsupported seed object directory")
    for name in ("alternates", "http-alternates"):
        if os.path.lexists(objects / "info" / name):
            raise ValueError("external object store")
    def walk_error(exc):
        raise exc
    for folder, dirs, files in os.walk(objects, followlinks=False, onerror=walk_error):
        for name in dirs + files:
            path = Path(folder) / name
            mode = path.lstat().st_mode
            if is_link(path) or not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                raise ValueError("unsupported seed object entry")
    fmt = git(["rev-parse", "--show-object-format"], seed).strip()
    if fmt not in {"sha1", "sha256"}:
        raise ValueError("unsupported object format")
    git(["init", "--quiet", "--object-format=" + fmt, str(dest)], seed.parent)
    metadata = dest / ".git"
    shutil.copytree(objects, metadata / "objects", dirs_exist_ok=True)
    shallow = seed / "shallow"
    if os.path.lexists(shallow):
        if is_link(shallow) or not shallow.is_file():
            raise ValueError("unsupported shallow boundary")
        shutil.copy2(shallow, metadata / "shallow")
    git(["symbolic-ref", "HEAD", "refs/heads/cloneparity-proof"], dest)
    git(["update-ref", "refs/heads/cloneparity-proof", commit], dest)
    # A transport clone also carries tags. Preserve them (including annotated
    # tag objects) for version discovery such as git describe.
    tags = git(["for-each-ref", "--format=%(objectname) %(refname)", "refs/tags"], seed)
    if tags:
        updates = []
        for line in tags.splitlines():
            oid, sep, name = line.partition(" ")
            if (not sep or len(oid) not in (40, 64)
                    or any(c not in "0123456789abcdef" for c in oid)
                    or not name.startswith("refs/tags/")
                    or "\ufffd" in name or any(c.isspace() for c in name)):
                raise ValueError("unsupported tag reference")
            # NUL framing prevents Python's Windows text-mode stdin from
            # translating LF to CRLF, which update-ref rejects as extra input.
            updates.append("create " + name + "\0" + oid + "\0")
        git(["update-ref", "--stdin", "-z"], dest, input="".join(updates))
    git(["checkout", "--quiet", "--detach", commit], dest)


def _make_checkout(seed, dest, commit, copy_objects):
    if copy_objects:
        try:
            _copy_checkout_objects(seed, dest, commit)
            return "object_copy"
        except (OSError, ValueError, GitError, RecursionError):
            if not remove_tree(dest):
                raise UsageError("could not remove incomplete object-copy checkout")
            _checkout(seed, dest, commit)
            return "transport_fallback"
    _checkout(seed, dest, commit)
    return "transport"


def _reuse_fingerprint(root, diagnostics=None, max_seconds=REUSE_SCAN_SECONDS):
    """Fingerprint a disposable checkout, including its private Git directory.

    Only reuse an unchanged regular tree. Refuse links, hardlinks, special
    files, reparse points, unstable reads and oversized trees. This is a
    conservative optimization for trusted commands, not a sandbox.
    """
    digest = hashlib.sha256()
    remaining = REUSE_MAX_BYTES
    count = 0
    if not math.isfinite(max_seconds) or max_seconds < 0:
        if diagnostics is not None:
            diagnostics.append("invalid reuse time budget")
        return None
    deadline = time.monotonic() + max_seconds

    def check_time():
        if time.monotonic() >= deadline:
            raise ValueError("reuse time budget exceeded")

    def stamp(st, change):
        return (st.st_mode, st.st_size, st.st_mtime_ns, change,
                st.st_ino, st.st_dev, st.st_nlink, getattr(st, "st_file_attributes", 0))

    def open_stamp(st, change):
        # Windows fstat may omit fields available via lstat (notably file
        # attributes). Keep the full path stamp before/after, but compare
        # only portable handle fields on Windows.
        if os.name == "nt":
            return (stat.S_IFMT(st.st_mode), st.st_size, st.st_mtime_ns, change)
        return stamp(st, change)

    def visit(path, relative):
        nonlocal remaining, count
        check_time()
        count += 1
        if count > REUSE_MAX_ENTRIES:
            raise ValueError("reuse entry limit")
        before = path.lstat()
        if stat.S_ISLNK(before.st_mode) or getattr(before, "st_file_attributes", 0) & 0x400:
            raise ValueError("linked checkout entry")
        before_change = stat_change_ns(before, path=path)
        before_stamp = stamp(before, before_change)
        digest.update(json.dumps([relative, before_stamp], ensure_ascii=True,
                                 separators=(",", ":")).encode() + b"\0")
        if stat.S_ISDIR(before.st_mode):
            with os.scandir(path) as entries:
                names = []
                for entry in entries:
                    check_time()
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
            expected_handle = open_stamp(before, before_change)
            with path.open("rb") as stream:
                fd = stream.fileno()
                opened = os.fstat(fd)
                if open_stamp(opened, stat_change_ns(opened, fd=fd)) != expected_handle:
                    raise ValueError("checkout file changed")
                while True:
                    check_time()
                    block = stream.read(CHUNK)
                    if not block:
                        break
                    size += len(block)
                    if size > before.st_size:
                        raise ValueError("checkout file changed")
                    h.update(block)
                after_handle = os.fstat(fd)
                if open_stamp(after_handle, stat_change_ns(after_handle, fd=fd)) != expected_handle:
                    raise ValueError("checkout file changed")
            if size != before.st_size:
                raise ValueError("checkout file changed")
            remaining -= size
            digest.update(h.digest())
        else:
            raise ValueError("unsupported checkout entry")
        after = path.lstat()
        if stamp(after, stat_change_ns(after, path=path)) != before_stamp:
            raise ValueError("checkout changed during fingerprint")

    try:
        visit(root, "")
        check_time()
    except (OSError, ValueError, RecursionError) as exc:
        if diagnostics is not None:
            # Never include paths or arbitrary OS exception text.
            diagnostics.append(str(exc) if isinstance(exc, ValueError)
                               else type(exc).__name__)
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


def _check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise KeyboardInterrupt


def _execute(command, setup, cwd, env, timeout, log_dir, cancel=None, collect_resources=False):
    _check_cancel(cancel)
    start = time.monotonic()
    setup_duration = None
    env = dict(env)
    if os.name != "nt":
        env["PWD"] = str(cwd)
    phase = "command"
    if setup:
        phase = "setup"
        result = run_command(setup, cwd, env, timeout, log_dir / "setup.log", 8, cancel=cancel)
        setup_duration = result.duration
        if result.passed:
            phase = "command"
    if phase == "command":
        _check_cancel(cancel)
        result = run_command(command, cwd, env, timeout, log_dir / "command.log", 8, cancel=cancel,
                             collect_resources=collect_resources)
    # A setup failure means the requested test did not run. Do not compare
    # infrastructure/setup failures with actual command failures.
    status = "passed" if result.passed else (
        "inconclusive" if phase == "setup" or result.timed_out or result.error
        or result.returncode is None else "failed")
    return {"status": status, "phase": phase, "exit_code": result.returncode,
            "timed_out": result.timed_out, "duration_seconds": round(time.monotonic() - start, 3),
            "command_duration_seconds": result.duration if phase == "command" else None,
            "setup_duration_seconds": setup_duration,
            "resources": result.resources if phase == "command" else None,
            "error": clean_text(result.error), "output_tail": clean_text(result.output_tail)}


def _timed(timings, key, fn, *args):
    start = time.monotonic()
    try:
        return fn(*args)
    finally:
        timings[key] += time.monotonic() - start


def prove(args, command, setup, cancel=None):
    """Ensure callers cannot receive a successful verdict after cleanup failed."""
    data, code = _prove(args, command, setup, cancel)
    if data.get("cleanup_ok") is False:
        data["snapshot_status"] = "inconclusive"
        data["comparison"] = None
        return data, 2
    return data, code


def _prove(args, command, setup, cancel=None):
    _check_cancel(cancel)
    started = time.monotonic()
    timings = dict.fromkeys(("capture", "seed", "checkout", "overlay", "execution",
                            "revalidation", "reuse_check", "cleanup"), 0.0)
    root = repo_root(args.repo)
    if type(args.max_mib) is not int or not 1 <= args.max_mib <= 8192:
        raise UsageError("--max-mib must be between 1 and 8192")
    if type(args.repeat) is not int or not 1 <= args.repeat <= 3:
        raise UsageError("--repeat must be between 1 and 3")
    if args.expect_snapshot is not None:
        expected = args.expect_snapshot.lower()
        if len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected):
            raise UsageError("--expect-snapshot requires a 64-digit SHA-256")
    limit = args.max_mib * 1024 * 1024
    snapshot = _timed(timings, "capture", _capture, root, limit)
    _check_cancel(cancel)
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
            "checkout_creation": {"object_copy": 0, "transport": 0, "transport_fallback": 0},
            "reuse_rejections": [],
            "reuse_time_budget_seconds": REUSE_TOTAL_SECONDS,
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
        _check_cancel(cancel)
        seed = _timed(timings, "seed", _private_seed, root, work, snapshot.head)
        _check_cancel(cancel)
        stats = data["checkout_reuse"]

        def fingerprint_checkout(dest):
            # The entire proof gets one budget, not one per experiment.
            # A slow filesystem must not make reuse much more costly than
            # simply creating another independent checkout.
            budget = min(REUSE_SCAN_SECONDS,
                         max(0.0, REUSE_TOTAL_SECONDS - timings["reuse_check"]))
            return _timed(timings, "reuse_check", _reuse_fingerprint, dest,
                          data["reuse_rejections"], budget)

        for label in (["candidate", "head"] if args.against_head else ["candidate"]):
            dest = None
            fingerprint = None
            for i in range(args.repeat):
                _check_cancel(cancel)
                reused = False
                if dest is not None:
                    reasons = data["reuse_rejections"]
                    current = fingerprint_checkout(dest) if fingerprint is not None else None
                    if fingerprint is not None and current == fingerprint:
                        reused = True
                        stats["reused"] += 1
                    else:
                        stats["rejected"] += 1
                        if fingerprint is not None and current is not None:
                            reasons.append("checkout fingerprint changed")
                        if not _timed(timings, "cleanup", remove_tree, dest):
                            raise UsageError("could not remove a disposable proof checkout")
                        dest = None
                        fingerprint = None
                if dest is None:
                    dest = work / f"{label}-{i + 1}"
                    method = _timed(timings, "checkout", _make_checkout, seed, dest,
                                    snapshot.head, args.copy_objects)
                    data["checkout_creation"][method] += 1
                    stats["created"] += 1
                    if label == "candidate":
                        _timed(timings, "overlay", _overlay, root, dest, snapshot)
                    if args.reuse_checkout and i + 1 < args.repeat:
                        fingerprint = fingerprint_checkout(dest)
                if _timed(timings, "revalidation", _capture, root, limit) != snapshot:
                    data["snapshot_status"] = "source_changed"
                    data["source_unchanged"] = False
                    return data, 2
                log_dir = work / f"log-{label}-{i + 1}"
                log_dir.mkdir()
                outcome = _timed(timings, "execution", _execute,
                                 command, setup, dest, env, args.timeout, log_dir, cancel)
                outcome["checkout_reused"] = reused
                data["candidate_runs" if label == "candidate" else "head_runs"].append(outcome)
                # Revalidate working bytes and staging after every command.
                try:
                    stable = _timed(timings, "revalidation", _capture, root, limit) == snapshot
                except (UsageError, OSError, GitError):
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
