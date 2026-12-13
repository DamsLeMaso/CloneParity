"""Thin wrappers around the git command line."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path


class GitError(RuntimeError):
    pass


def git(args: list[str], cwd: str | os.PathLike) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def repo_root(path: str | os.PathLike) -> Path:
    return Path(git(["rev-parse", "--show-toplevel"], path).strip()).resolve()


def head_commit(repo: Path) -> str:
    return git(["rev-parse", "HEAD"], repo).strip()


def ignored_paths(repo: Path) -> list[str]:
    """Ignored files and fully ignored directories (directories end with '/')."""
    out = git(
        ["ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"],
        repo,
    )
    return sorted(p for p in out.split("\0") if p)


def dirty_state(repo: Path) -> list[str]:
    """Tracked changes and untracked (non-ignored) files that a clone will not have."""
    out = git(["status", "--porcelain", "-z", "--untracked-files=normal"], repo)
    return [entry for entry in out.split("\0") if entry]


def clone(repo: Path, dest: Path) -> None:
    git(["clone", "--quiet", "--no-hardlinks", str(repo), str(dest)], repo.parent)


def _make_writable(func, path, _exc):
    os.chmod(path, stat.S_IWRITE)
    func(path)


def remove_tree(path: str | os.PathLike) -> None:
    """rmtree that also handles read-only git objects on Windows."""
    if not os.path.exists(path):
        return
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_make_writable)
    else:  # pragma: no cover - depends on interpreter version
        shutil.rmtree(path, onerror=_make_writable)
