"""Helpers that build throwaway git repositories for the tests."""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

from cloneparity.gitutil import remove_tree


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=CloneParity Tests", "-c", "user.email=tests@example.invalid",
         "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
        cwd=repo, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


class TempRepo:
    """A git repository with committed ``tracked`` files and ignored ``local`` files."""

    def __init__(self, gitignore: str, tracked: dict | None = None, local: dict | None = None):
        self.tmp = tempfile.mkdtemp(prefix="cloneparity-test-")
        self.path = Path(self.tmp) / "repo"
        self.path.mkdir()
        git(self.path, "init", "-q")
        files = {".gitignore": gitignore, **(tracked or {})}
        self.write(files)
        git(self.path, "add", "-A")
        git(self.path, "commit", "-q", "-m", "init")
        self.write(local or {})

    def write(self, files: dict) -> None:
        for rel, content in files.items():
            target = self.path / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

    def cleanup(self) -> None:
        remove_tree(self.tmp)


def requires(*paths: str) -> list[str]:
    """A command that succeeds only when every path exists in the current directory."""
    code = (
        "import pathlib, sys; "
        f"missing = [p for p in {list(paths)!r} if not pathlib.Path(p).exists()]; "
        "print('missing:', missing) if missing else print('ok'); "
        "sys.exit(1 if missing else 0)"
    )
    return [sys.executable, "-c", code]
