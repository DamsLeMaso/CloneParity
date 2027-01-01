"""Thin wrappers around the git command line.

Every command run against the user's repository is read-only:
GIT_OPTIONAL_LOCKS=0 stops `git status` and friends from refreshing the index.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Repository-local settings that change what a checkout contains or how it
# behaves. core.symlinks/filemode/ignorecase are left out: git init and git
# clone probe the filesystem and write them in every new repository.
CHECKOUT_CONFIG_PREFIXES = (
    "core.autocrlf", "core.eol",
    "core.hookspath", "core.attributesfile", "core.excludesfile", "filter.", "lfs.",
    "include.", "includeif.", "submodule.", "url.",
)


class GitError(RuntimeError):
    pass


# Variables that tie git to one particular repository (`git rev-parse
# --local-env-vars`). Inherited from a hook or an alias, they would make git
# commands, in CloneParity or in the user's command, act on the original
# repository instead of the disposable checkout.
GIT_LOCAL_ENV = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
    "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE",
    "GIT_INDEX_FILE", "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE", "GIT_PREFIX", "GIT_SHALLOW_FILE",
    "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_QUARANTINE_PATH",
)


_CONFIG_ENV = ("GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT")


def without_git_locals(env: dict, keep_config: bool = False) -> dict:
    """``env`` without the variables that point git at one repository. The
    user's command gets none of them, as git does for hooks run in another
    repository. CloneParity's own git calls keep configuration passed through
    the environment (``-c`` / ``GIT_CONFIG_COUNT``), e.g. ``safe.directory``
    in a CI container: it names no repository."""
    upper = {n.upper() for n in GIT_LOCAL_ENV} - (set(_CONFIG_ENV) if keep_config else set())
    return {k: v for k, v in env.items() if k.upper() not in upper and (keep_config or not (
            k.upper().startswith("GIT_CONFIG_KEY_") or k.upper().startswith("GIT_CONFIG_VALUE_")))}


def _env() -> dict:
    env = without_git_locals(dict(os.environ), keep_config=True)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_LFS_SKIP_SMUDGE"] = "1"
    return env


def git(args: list[str], cwd: str | os.PathLike, check: bool = True, input: str | None = None,
        *, allowed_returncodes: tuple[int, ...] = (0,)) -> str:
    # Machine-readable Git output uses NUL records whose fields can contain
    # literal CR/LF bytes. Text mode would translate newlines and corrupt them.
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=off", *args], cwd=str(cwd), env=_env(),
        input=None if input is None else input.encode("utf-8"),
        stdin=subprocess.DEVNULL if input is None else None, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if check and proc.returncode not in allowed_returncodes:
        raise GitError(f"git {' '.join(args)} failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc.stdout.decode("utf-8", "replace")


def git_returncode(args: list[str], cwd: str | os.PathLike) -> int:
    """Exit code of a git command whose output is not needed."""
    return subprocess.run(["git", *args], cwd=str(cwd), env=_env(), stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode


def git_version() -> str:
    try:
        return git(["--version"], ".").strip() or "unknown"
    except (GitError, OSError):
        return "unknown"


def repo_root(path: str | os.PathLike) -> Path:
    if not os.path.isdir(path):
        raise GitError(f"not a directory: {path}")
    root = git(["rev-parse", "--show-toplevel"], path).rstrip("\r\n")
    if not root or not os.path.isabs(root):
        raise GitError("Git returned an invalid repository root")
    return Path(root).resolve()


def head_commit(repo: Path) -> str:
    out = git(["rev-parse", "--verify", "--quiet", "HEAD"], repo, check=False).strip()
    if not out:
        raise GitError("the repository has no commit yet, so a fresh clone would be empty and every file "
                       "is local state; commit the project first")
    if len(out) not in (40, 64) or any(c not in "0123456789abcdef" for c in out):
        raise GitError("Git returned an invalid HEAD object ID")
    return out


def _z(out: str) -> list[str]:
    return [p for p in out.split("\0") if p]


def untracked_paths(repo: Path, ignored: bool) -> list[str]:
    """Untracked (or ignored) paths; fully untracked directories end with '/'.
    Empty directories are listed too: code may need one to exist (an output
    or temp folder), and a fresh clone never has it."""
    args = ["ls-files", "--others", "--exclude-standard", "--directory", "-z"]
    if ignored:
        args.insert(2, "--ignored")
    out = git(args, repo)
    if out and (not out.endswith("\0") or "" in out[:-1].split("\0")):
        raise GitError("malformed untracked-path inspection output")
    return sorted(_z(out))


def ignored_among(repo: Path, paths: list[str]) -> set[str]:
    """The given paths (directories ending with '/') that .gitignore rules
    ignore. Git does not list ignored files inside untracked directories."""
    if not paths:
        return set()
    # check-ignore exits 1 when no paths match, but other nonzero exits
    # indicate an inspection failure rather than an empty result.
    out = git(["check-ignore", "-z", "--stdin"], repo, input="\0".join(paths) + "\0",
              allowed_returncodes=(0, 1))
    if out and not out.endswith("\0"):
        raise GitError("malformed Git ignore inspection output")
    return set(_z(out))


def changed_paths(repo: Path) -> list[tuple[str, str]]:
    """(status, path) of tracked paths whose working-tree state differs from HEAD."""
    out = git(["diff", "--no-ext-diff", "--no-textconv", "--name-status", "--no-renames",
               "-z", "HEAD", "--"], repo)
    if not out:
        return []
    if not out.endswith("\0"):
        raise GitError("malformed Git name-status framing")
    items = out[:-1].split("\0")
    if len(items) % 2 or any(not item for item in items):
        raise GitError("malformed Git name-status framing")
    if any(len(items[i]) != 1 for i in range(0, len(items), 2)):
        raise GitError("malformed Git name-status framing")
    return [(items[i], items[i + 1]) for i in range(0, len(items), 2)]


def gitlinks(repo: Path) -> set[str]:
    """Paths of submodules (gitlinks) at HEAD."""
    out = git(["ls-tree", "-r", "-z", "HEAD"], repo)
    if out and not out.endswith("\0"):
        raise GitError("incomplete Git tree listing")
    links = set()
    for entry in (out[:-1].split("\0") if out else []):
        meta, sep, path = entry.partition("\t")
        fields = meta.split(" ")
        if (not sep or not path or len(fields) != 3
                or len(fields[2]) not in (40, 64)
                or any(c not in "0123456789abcdef" for c in fields[2])
                or (fields[0], fields[1]) not in {
                    ("100644", "blob"), ("100755", "blob"),
                    ("120000", "blob"), ("160000", "commit")}):
            raise GitError("invalid Git tree listing")
        if fields[0] == "160000":
            links.add(path)
    return links


def local_checkout_config(repo: Path) -> list[str]:
    """Repository-local config keys that a fresh clone will not inherit."""
    out = git(["config", "--local", "--name-only", "--list"], repo)
    keys = sorted({k for k in out.splitlines() if k.lower().startswith(CHECKOUT_CONFIG_PREFIXES)})
    return keys


def is_shallow(repo: Path) -> bool:
    out = git(["rev-parse", "--is-shallow-repository"], repo).strip()
    if out not in ("true", "false"):
        raise GitError("unexpected shallow repository inspection result")
    return out == "true"


def is_linked_worktree(repo: Path) -> bool:
    git_dir = git(["rev-parse", "--absolute-git-dir"], repo).strip()
    common = git(["rev-parse", "--git-common-dir"], repo).strip()
    if not git_dir or not common:
        raise GitError("Git worktree inspection returned an empty directory")
    common_path = Path(common) if os.path.isabs(common) else (repo / common)
    return Path(git_dir).resolve() != common_path.resolve()


def uses_lfs(repo: Path) -> bool:
    # grep distinguishes a successful match (0), no match (1) and errors.
    # Do not let a failed inspection masquerade as an unsupported-feature check
    # that passed. Quiet mode avoids collecting all matching path names.
    code = git_returncode(["grep", "-I", "-F", "-q", "-e", "filter=lfs", "HEAD", "--",
                           ".gitattributes", "*/.gitattributes"], repo)
    if code not in (0, 1):
        raise GitError(f"Git LFS attribute inspection failed (exit {code})")
    return code == 0


def make_seed(repo: Path, dest: Path) -> None:
    """Bare copy of the repository's objects, made once per analysis.
    No hardlinks, so nothing done in a clone can reach the original files."""
    git(["clone", "--quiet", "--bare", "--no-hardlinks", str(repo), str(dest)], repo.parent)


def checkout(seed: Path, dest: Path, commit: str, layout: str) -> None:
    """Create an independent checkout of ``commit`` at ``dest``.

    layout="clone": a regular clone (`.git` directory) sharing the seed's objects.
    layout="worktree": a linked worktree of the seed (`.git` is a file).
    """
    if layout == "worktree":
        git(["worktree", "add", "--quiet", "--detach", str(dest), commit], seed)
        return
    git(["clone", "--quiet", "--shared", "--no-checkout", str(seed), str(dest)], seed.parent)
    git(["-c", "advice.detachedHead=false", "checkout", "--quiet", "--detach", commit], dest)


_NT_EPOCH_OFFSET = 116_444_736_000_000_000
_NT_API = None


def _nt_api():
    global _NT_API
    if _NT_API is None:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        k32.GetFileInformationByHandleEx.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
                                                     wintypes.DWORD)
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        _NT_API = (ctypes, wintypes, k32)
    return _NT_API


def _nt_file_change_time_ns(handle):
    """NTFS ChangeTime of an open handle, in nanoseconds since the Unix epoch."""
    try:
        ctypes, _, k32 = _nt_api()
        info = (ctypes.c_int64 * 5)()  # FILE_BASIC_INFO: 4 times + attributes (padded)
        if not k32.GetFileInformationByHandleEx(handle, 0, info, ctypes.sizeof(info)):
            return None
        # ChangeTime counts 100 ns units since 1601; convert to the Unix epoch
        # of st_mtime_ns and time.time_ns(), which it is compared with.
        return (info[3] - _NT_EPOCH_OFFSET) * 100
    except (OSError, AttributeError, ImportError, TypeError, ValueError):
        return None


def _nt_fd_change_time_ns(fd):
    try:
        import msvcrt
        handle = msvcrt.get_osfhandle(fd)
    except (OSError, AttributeError, ImportError, ValueError):
        return None
    if handle is None or handle == -1:
        return None
    return _nt_file_change_time_ns(handle)


def _nt_path_change_time_ns(path):
    try:
        _, wintypes, k32 = _nt_api()
        # FILE_READ_ATTRIBUTES, share read/write/delete, OPEN_EXISTING,
        # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT
        handle = k32.CreateFileW(os.fsdecode(path), 0x80, 7, None, 3, 0x02000000 | 0x00200000, None)
        if handle in (None, wintypes.HANDLE(-1).value):
            return None
        try:
            return _nt_file_change_time_ns(handle)
        finally:
            k32.CloseHandle(handle)
    except (OSError, AttributeError, ImportError, TypeError, ValueError):
        return None


def _path_is_reparse(path) -> bool:
    """True only if ``path`` itself is a reparse point, without following it.

    ``lstat`` already reports the attributes, but a path swapped after that
    check could still be opened through its target on Windows (no
    ``O_NOFOLLOW``). Reading the attributes from a handle opened with
    ``FILE_FLAG_OPEN_REPARSE_POINT`` closes that gap. Unknown/failed reads
    return False so callers keep their existing checks."""
    if os.name != "nt":
        return False
    try:
        ctypes, wintypes, k32 = _nt_api()
        # FILE_READ_ATTRIBUTES, share read/write/delete, OPEN_EXISTING,
        # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT
        handle = k32.CreateFileW(os.fsdecode(path), 0x80, 7, None, 3, 0x02000000 | 0x00200000, None)
        if handle in (None, wintypes.HANDLE(-1).value):
            return False
        try:
            info = (ctypes.c_uint32 * 2)()  # FILE_ATTRIBUTE_TAG_INFO
            if not k32.GetFileInformationByHandleEx(handle, 9, info, ctypes.sizeof(info)):
                return False
            return bool(info[0] & 0x400)
        finally:
            k32.CloseHandle(handle)
    except (OSError, AttributeError, ImportError, TypeError, ValueError):
        return False


def stat_change_ns(st, path=None, fd=None) -> int:
    """Comparable change time for path lstat and open-handle fstat results.

    POSIX: st_ctime_ns. Windows: the NTFS ChangeTime, read from a handle to
    ``path`` or to the open ``fd`` (CPython path stat reports creation time
    as st_ctime, and older fstat did too). Without a handle, fall back to
    creation time, which is at least the same value for lstat and fstat."""
    if os.name != "nt":
        return st.st_ctime_ns
    if fd is not None:
        value = _nt_fd_change_time_ns(fd)
        if value is not None:
            return value
    if path is not None:
        value = _nt_path_change_time_ns(path)
        if value is not None:
            return value
    birth = getattr(st, "st_birthtime_ns", None)
    return st.st_ctime_ns if birth is None else birth


def _metadata_stamp(st, path=None, fd=None) -> tuple:
    return (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_nlink,
            st.st_mtime_ns, stat_change_ns(st, path=path, fd=fd),
            getattr(st, "st_file_attributes", 0) & 0x400)


def _read_hook(path: str, st: os.stat_result) -> bytes:
    """Digest a regular hook without following a substituted link."""
    if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1
            or getattr(st, "st_file_attributes", 0) & 0x400):
        raise OSError(f"hook is not a regular file: {path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    expected = _metadata_stamp(st, path=path)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or getattr(opened, "st_file_attributes", 0) & 0x400
                or _metadata_stamp(opened, fd=fd) != expected):
            raise OSError(f"hook changed while reading: {path}")
        content = hashlib.sha256()
        size = 0
        while block := os.read(fd, 1024 * 1024):
            content.update(block)
            size += len(block)
        after = os.fstat(fd)
        after_stamp = _metadata_stamp(after, fd=fd)
    finally:
        os.close(fd)
    if (size != st.st_size or not stat.S_ISREG(after.st_mode) or after.st_nlink != 1
            or getattr(after, "st_file_attributes", 0) & 0x400
            or after_stamp != expected):
        raise OSError(f"hook changed while reading: {path}")
    try:
        current = os.lstat(path)
    except FileNotFoundError:
        raise OSError(f"hook changed while reading: {path}") from None
    if (not stat.S_ISREG(current.st_mode) or current.st_nlink != 1
            or getattr(current, "st_file_attributes", 0) & 0x400
            or _metadata_stamp(current, path=path) != expected):
        raise OSError(f"hook changed while reading: {path}")
    return content.digest()


def _read_git_file(path: Path, label: str) -> bytes | None:
    """Read one Git metadata file, or return None only when it is really absent."""
    try:
        st = path.lstat()
    except FileNotFoundError:
        # Confirm absence through the read path so an access error can never
        # be reported as a missing file.  A file appearing here is a race.
        try:
            path.read_bytes()
        except FileNotFoundError:
            return None
        raise OSError(f"{label} appeared while inspecting: {path}")
    if (stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1
            or getattr(st, "st_file_attributes", 0) & 0x400):
        raise OSError(f"{label} is not a regular file: {path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    expected = _metadata_stamp(st, path=path)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise OSError(f"{label} changed while reading: {path}") from None
    try:
        opened = os.fstat(fd)
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or getattr(opened, "st_file_attributes", 0) & 0x400
                or _metadata_stamp(opened, fd=fd) != expected):
            raise OSError(f"{label} changed while reading: {path}")
        chunks = []
        size = 0
        while block := os.read(fd, 1024 * 1024):
            chunks.append(block)
            size += len(block)
        after = os.fstat(fd)
        after_stamp = _metadata_stamp(after, fd=fd)
    finally:
        os.close(fd)
    if (size != st.st_size or not stat.S_ISREG(after.st_mode) or after.st_nlink != 1
            or getattr(after, "st_file_attributes", 0) & 0x400
            or after_stamp != expected):
        raise OSError(f"{label} changed while reading: {path}")
    try:
        current = path.lstat()
    except FileNotFoundError:
        raise OSError(f"{label} changed while reading: {path}") from None
    if (not stat.S_ISREG(current.st_mode) or current.st_nlink != 1
            or getattr(current, "st_file_attributes", 0) & 0x400
            or _metadata_stamp(current, path=path) != expected):
        raise OSError(f"{label} changed while reading: {path}")
    return b"".join(chunks)


def _git_path(repo: Path, name: str) -> str:
    """One Git path without ambiguity from newlines in the path itself.

    `git rev-parse --git-path` ends every answer with exactly one newline.
    Querying one path per process lets us remove only that terminator: a
    repository path or hooks directory may contain newlines, including a
    trailing one, and must not be split or stripped."""
    out = git(["rev-parse", "--git-path", name], repo)
    if os.name == "nt" and out.endswith("\r\n"):
        out = out[:-2]
    elif out.endswith("\n"):
        out = out[:-1]
    if not out:
        raise GitError("Git returned an empty repository path")
    return out


def _git_paths(repo: Path, names: tuple[str, ...]) -> list[str]:
    """Ask all paths in one Git process when their newline framing is unambiguous.

    Each answer ends with one newline, so the output holds exactly one newline
    per name only when no path itself contains a newline. Ambiguous output is
    queried one path per process instead of guessing where lines split."""
    out = git(["rev-parse", *(a for n in names for a in ("--git-path", n))], repo)
    if out.endswith("\n") and out.count("\n") == len(names):
        paths = out[:-1].split("\n")
        if os.name == "nt":
            paths = [path[:-1] if path.endswith("\r") else path for path in paths]
        if all(paths):
            return paths
    return [_git_path(repo, name) for name in names]


def git_state(dest: Path) -> str:
    """Fingerprint of the git state a command could change in a checkout:
    HEAD (commit and branch), refs (including the stash), configuration,
    shallow boundary, index flags hidden from `git status`, hooks and info files."""
    h = hashlib.sha256()
    # Runs twice per experiment and starting git is slow on Windows: run the
    # independent read-only inspections together. Paths are queried one by one
    # so a newline in a repository or hooks path cannot be confused with the
    # output framing. %(HEAD) marks the ref HEAD points to, and the HEAD file
    # names it even when that branch has no commit yet, so HEAD itself is
    # fingerprinted through refs and the HEAD file (works when unborn).
    names = ("HEAD", "shallow", "hooks", "info")
    with ThreadPoolExecutor(4) as pool:
        paths_future = pool.submit(_git_paths, dest, names)
        refs_future = pool.submit(git, ["for-each-ref", "--format=%(HEAD) %(refname) %(objectname)"], dest)
        config_future = pool.submit(git, ["config", "--list", "-z"], dest)
        index_future = pool.submit(git, ["ls-files", "-v", "-z"], dest)
        head_path, shallow_path, hooks, info = paths_future.result()
        refs, config, index = (future.result() for future in
                               (refs_future, config_future, index_future))
    for value in (refs, config):
        h.update(value.encode("utf-8", "replace") + b"\0")
    # skip-worktree (S) and assume-unchanged (lowercase) entries survive `reset --hard`.
    flags = [e for e in _z(index) if e[:1] == "S" or e[:1].islower()]
    h.update("\0".join(flags).encode("utf-8", "replace") + b"\0")
    for name, path in (("HEAD", head_path), ("shallow", shallow_path)):
        data = _read_git_file(Path(dest, path), name)
        if data is None:
            h.update(f"no {name}\0".encode())
        else:
            h.update(data + b"\0")
    for name, path in (("hooks", hooks), ("info", info)):
        folder = Path(dest, path)
        try:
            folder_st = folder.lstat()
        except FileNotFoundError:
            folder_st = None
        if folder_st is not None and (
                stat.S_ISLNK(folder_st.st_mode) or not stat.S_ISDIR(folder_st.st_mode)
                or getattr(folder_st, "st_file_attributes", 0) & 0x400):
            raise OSError(f"{name} is not a regular directory: {folder}")
        try:
            with os.scandir(folder) as scan:
                entries = sorted(scan, key=lambda e: e.name)
        except FileNotFoundError:
            if folder_st is None:
                h.update(f"{name}: missing\n".encode())
                continue
            raise OSError(f"{name} changed while inspecting: {folder}") from None
        if folder_st is None:
            raise OSError(f"{name} appeared while inspecting: {folder}")
        for entry in entries:
            # DirEntry.stat on Windows can omit fields lstat reports (st_nlink),
            # so read the full stat through lstat.
            st = os.lstat(entry.path)
            h.update(f"{name}/{entry.name}|{st.st_mode}|{st.st_size}|{st.st_mtime_ns}"
                     f"|{st.st_nlink}|{getattr(st, 'st_file_attributes', 0)}\n".encode())
            if stat.S_ISLNK(st.st_mode):
                # A command can repoint a link while preserving its timestamp.
                h.update(os.fsencode(os.readlink(entry.path)) + b"\0")
            elif (stat.S_ISREG(st.st_mode)
                    and not getattr(st, "st_file_attributes", 0) & 0x400):
                h.update(_read_hook(entry.path, st))
        try:
            after_folder = folder.lstat()
        except FileNotFoundError:
            raise OSError(f"{name} changed while inspecting: {folder}") from None
        if (_metadata_stamp(after_folder, path=folder)
                != _metadata_stamp(folder_st, path=folder)):
            raise OSError(f"{name} changed while inspecting: {folder}")
    return h.hexdigest()

def _scan_tree(root: Path, writable: bool) -> bool:
    """True if the tree holds a link, a junction or another reparse point,
    a directory that cannot be listed, or (when ``writable``) a read-only entry
    outside the top-level `.git`, where git keeps its objects read-only.
    Uses os.scandir to list names and lstat for full metadata, since Windows
    DirEntry.stat can omit fields such as st_nlink."""
    try:
        root_stat = root.lstat()
    except OSError:
        return True
    if (not stat.S_ISDIR(root_stat.st_mode)
            or getattr(root_stat, "st_file_attributes", 0) & 0x400
            or (writable and not root_stat.st_mode & stat.S_IWUSR)):
        return True
    git_dir = os.path.join(str(root), ".git")
    stack = [(str(root), writable)]
    while stack:
        folder, check_writable = stack.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    st = os.lstat(entry.path)
                    if (stat.S_ISLNK(st.st_mode)
                            or getattr(st, "st_file_attributes", 0) & 0x400
                            or not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode))):
                        return True
                    # Resetting a hardlinked working file can affect another checkout or path.
                    if stat.S_ISREG(st.st_mode) and st.st_nlink != 1:
                        return True
                    if check_writable and not st.st_mode & stat.S_IWUSR:
                        return True
                    if stat.S_ISDIR(st.st_mode):
                        stack.append((entry.path, check_writable and entry.path != git_dir))
        except OSError:
            return True
    return False


def reusable_tree(root: Path) -> bool:
    """A used checkout can be reset in place only if it holds no link, no
    unreadable directory and no read-only entry in the working tree: git
    ignores write bits, so a read-only file would survive `git reset --hard`
    into the next experiment. Read-only files under `.git` (packs and loose
    objects, always written read-only) do not block reuse: what a command can
    change there is compared by git_state."""
    return not _scan_tree(root, writable=True)


def reset_checkout(dest: Path, commit: str) -> bool:
    """Bring a used checkout back to a clean ``commit``. Returns False if it is not clean afterwards."""
    try:
        git(["clean", "-ffdxq"], dest)
        git(["reset", "--hard", "--quiet", commit], dest)
        return git(["status", "--porcelain", "--ignored", "-z"], dest) == ""
    except (GitError, OSError):
        return False


def tracked_changes(dest: Path) -> list[str]:
    """Tracked files a command modified in a checkout."""
    out = git(["status", "--porcelain=v1", "-z", "--untracked-files=no", "--no-renames"], dest)
    if not out:
        return []
    if not out.endswith("\0"):
        raise GitError("malformed Git porcelain status output")
    rows = out[:-1].split("\0")
    if any(len(row) < 4 or row[2] != " " for row in rows):
        raise GitError("malformed Git porcelain status output")
    return [row[3:] for row in rows]


def _is_link(path: str | os.PathLike) -> bool:
    """Symbolic link, or any reparse point such as a Windows junction."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)


def _unlink_link(path: str | os.PathLike) -> None:
    """Remove a link itself, never what it points to (os.rmdir removes a junction)."""
    try:
        os.unlink(path)
    except OSError:
        os.rmdir(path)


def _writable_handler(root: str | os.PathLike):
    """rmtree error handler: unlink links without following them, and make
    read-only entries removable. Permissions are changed only inside ``root``."""
    top = os.path.abspath(root)

    def handler(func, path, _exc):
        try:
            if _is_link(path):
                _unlink_link(path)
                return
            # Deleting an entry needs a writable parent, and a directory needs
            # its search bit (S_IRWXU), not only read and write.
            parent = os.path.dirname(os.path.abspath(path))
            if (parent == top or parent.startswith(top + os.sep)) and not _is_link(parent):
                os.chmod(parent, os.lstat(parent).st_mode | stat.S_IRWXU)
            # chmod on a hardlink changes the shared inode, potentially outside root.
            st = os.lstat(path)
            if not (stat.S_ISREG(st.st_mode) and st.st_nlink > 1):
                os.chmod(path, stat.S_IRWXU if stat.S_ISDIR(st.st_mode) else stat.S_IWRITE | stat.S_IREAD)
            func(path)
        except OSError:
            pass
    return handler


def remove_tree(path: str | os.PathLike, attempts: int = 5) -> bool:
    """Remove a directory tree, retrying for files briefly locked (Windows).
    Returns False if the tree could not be fully removed."""
    if attempts < 1:
        raise ValueError("cleanup attempts must be positive")
    for attempt in range(attempts):
        if not os.path.lexists(path):
            return True
        # A FIFO or socket is not a directory either; unlink it without traversal.
        if _is_link(path) or not os.path.isdir(path):
            try:
                _unlink_link(path)
            except OSError:
                pass
        else:
            try:
                if sys.version_info >= (3, 12):
                    shutil.rmtree(path, onexc=_writable_handler(path))
                else:  # pragma: no cover - depends on interpreter version
                    shutil.rmtree(path, onerror=_writable_handler(path))
            except (OSError, RecursionError):
                # Preserve the cleanup contract even when traversal itself fails.
                pass
        if not os.path.lexists(path):
            return True
        if attempt + 1 < attempts:
            time.sleep(0.2 * (attempt + 1))
    return not os.path.lexists(path)
