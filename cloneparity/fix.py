"""Apply the fixes that are safe to automate, on explicit request (`check --fix`).

Only two things are done: stage the exact files that the analysis confirmed,
and list local-only files in `.worktreeinclude`. Nothing is committed, deleted
or overwritten. Everything else is returned as a remaining step.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from .gitutil import GitError, git, git_returncode
from .recommend import RUNNABLE, _arg, fix_plan
from .secretscan import is_secret_name, scan_bytes
from .workspace import is_link

MAX_STAGED_BYTES = 10 << 20


def _secret(rel: str, src: Path) -> str | None:
    """Stricter than the guard for temporary copies: a commit can be published.
    Every folder name, the whole content, third-party folders and UTF-16 count,
    and `--allow-secret` does not."""
    if any(is_secret_name(part) for part in rel.split("/")):
        return "secret file name"
    data = src.read_bytes()
    rule = scan_bytes(data) or (scan_bytes(data.replace(b"\0", b"")) if b"\0" in data else None)
    return f"secret-like content ({rule})" if rule else None


def _read_worktreeinclude(target: Path):
    """Return (lstat, text), or (None, "") when absent; never follow a link."""
    try:
        st = target.lstat()
    except FileNotFoundError:
        return None, ""
    if (is_link(target) or not stat.S_ISREG(st.st_mode)
            or getattr(st, "st_file_attributes", 0) & 0x400):
        raise OSError(f"{target.name} is not a regular file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(target, flags)
    try:
        opened = os.fstat(fd)
        if ((opened.st_dev, opened.st_ino) != (st.st_dev, st.st_ino)
                or not stat.S_ISREG(opened.st_mode)):
            raise OSError(f"{target.name} changed while reading")
        chunks = []
        while chunk := os.read(fd, 1 << 20):
            chunks.append(chunk)
        after = os.fstat(fd)
    finally:
        os.close(fd)
    stamp = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_mode)
    if stamp(st) != stamp(after) or after.st_size != len(b"".join(chunks)):
        raise OSError(f"{target.name} changed while reading")
    return st, b"".join(chunks).decode("utf-8")


def write_worktreeinclude(repo: Path, patterns: list[str]) -> list[str]:
    """Append the patterns missing from ``repo/.worktreeinclude``; return them."""
    target = repo / ".worktreeinclude"
    st, existing = _read_worktreeinclude(target)
    have = {line.strip().lstrip("/") for line in existing.splitlines()}  # `/x` already covers `x`
    new = [p for p in patterns if p not in have]
    if new:
        prefix = "" if not existing or existing.endswith("\n") else "\n"
        payload = (prefix + "# added by cloneparity\n" + "\n".join(new) + "\n").encode("utf-8")
        nofollow = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        if st is None:
            try:
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, 0o666)
            except FileExistsError:
                raise OSError(f"{target.name} appeared while updating") from None
        else:
            fd = os.open(target, os.O_WRONLY | os.O_APPEND | nofollow)
            opened = os.fstat(fd)
            if ((opened.st_dev, opened.st_ino) != (st.st_dev, st.st_ino)
                    or not stat.S_ISREG(opened.st_mode)):
                os.close(fd)
                raise OSError(f"{target.name} changed while updating")
        try:
            view = memoryview(payload)
            while view:
                written = os.write(fd, view)
                view = view[written:]
        finally:
            os.close(fd)
    return new


def _not_stageable(repo: Path, cause: dict) -> str | None:
    """Why ``cause`` must be staged by hand, if it must."""
    rel = cause["path"]
    src = repo.joinpath(*rel.split("/"))
    spec = ":(literal)" + rel
    if git_returncode(["diff", "--cached", "--quiet", "--", spec], repo):
        if git_returncode(["diff", "--quiet", "--", spec], repo):
            return "it already has different staged changes"
        return "already staged, commit it"
    if cause["kind"] == "deleted":
        return None
    if is_link(src) or not src.is_file():
        return "it is not a regular file: choose what to commit in it"
    try:
        if os.path.getsize(src) > MAX_STAGED_BYTES:
            return "it is larger than 10 MB"
        reason = _secret(rel, src)
    except OSError as exc:
        return f"it cannot be read ({exc.strerror})"
    return f"it looks like a secret ({reason})" if reason else None


def apply_fixes(repo: Path, causes: list[dict], cwd: str = "") -> dict:
    """Stage what belongs in the repository and list what stays local.

    Returns ``staged`` paths, ``worktreeinclude`` patterns added, ``skipped``
    (path: reason) and ``remaining``, a `fix_plan` for all other causes."""
    done: dict = {"staged": [], "worktreeinclude": [], "skipped": {}}
    local, remaining = [], []
    for c in causes:
        fix = c.get("fix")
        if c.get("effect") == "breaks" or fix not in ("commit", "copy"):
            remaining.append(c)
        elif fix == "copy":
            local.append(c)
        else:
            reason = _not_stageable(repo, c)
            if reason is None:
                try:
                    git(["add", "-u" if c["kind"] == "deleted" else "-f", "--", ":(literal)" + c["path"]], repo)
                    done["staged"].append(c["path"])
                    continue
                except GitError as exc:
                    reason = str(exc)
            done["skipped"][c["path"]] = reason
    patterns = fix_plan(local, lambda rel: repo.joinpath(*rel.split("/")).is_dir()).get("worktreeinclude", [])
    if patterns:
        try:
            done["worktreeinclude"] = write_worktreeinclude(repo, patterns)
        except (OSError, UnicodeError) as exc:
            done["skipped"][".worktreeinclude"] = f"cannot be updated ({exc}); add " + ", ".join(patterns)
    done["local"] = [c["path"] for c in local]
    done["remaining"] = fix_plan(remaining, lambda rel: repo.joinpath(*rel.split("/")).is_dir(), repo, cwd)
    return done


def shell_text(part: str) -> str:
    """A command argument as the user can type it again."""
    if part and all(ch.isalnum() or ch in "._-/+=:" + ("\\" if os.name == "nt" else "") for ch in part):
        return part
    if os.name == "nt" and not any(ch in part for ch in '$`"'):
        return f'"{part}"'
    return _arg(part)


def describe(done: dict, verify: str, root: str = "") -> str:
    """What was changed, how to undo it and what is left to do."""
    lines = []
    if done["staged"]:
        lines.append(f"staged {len(done['staged'])} item(s), not committed:")
        lines += [f"  {p}" for p in done["staged"]]
        lines.append("  undo: git " + (f"-C {shell_text(root)} " if root else "") + "--literal-pathspecs restore --staged -- " + " ".join(_arg(p) for p in done["staged"]))
    if done["worktreeinclude"]:
        lines.append(f"{len(done['worktreeinclude'])} pattern(s) added to .worktreeinclude: "
                     + ", ".join(done["worktreeinclude"]))
    for path, reason in done["skipped"].items():
        lines.append(f"not changed: {path}: {reason}")
    left = [f"  {item}" for key in ("setup", "env", "cleanup", "commit") for item in done["remaining"].get(key, [])]
    if done["local"]:
        left.append("  CI and fresh clones still lack " + ", ".join(done["local"])
                    + ": commit a template or create it in a setup step")
    if left:
        lines += ["left for you:", *left]
    if not lines:
        lines.append("nothing to change")
    steps = done["remaining"].get("setup", [])
    if steps and "--setup" not in verify:
        step = " && ".join(steps) if all(s in RUNNABLE for s in steps) else "INSTALL OR BUILD COMMAND"
        verify = verify.replace("cloneparity verify", f'cloneparity verify --setup "{step}"', 1)
    lines.append(("next: review and commit, then run: " if done["staged"] else "next, once done, run: ")
                 + verify)
    return "\n".join(lines)
