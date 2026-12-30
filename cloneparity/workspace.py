"""Safe transfer of working-tree state into a disposable checkout.

Rules enforced here:
- only paths inside the repository are read, only paths inside the
  checkout are written;
- a path is never written through a symlink or junction;
- symlinks are recreated only when they are relative and stay inside the
  repository; other links and Windows junctions are reported, not copied;
- secret-looking files are withheld (see secretscan);
- unreadable or locked files are reported, not fatal.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import shutil
import stat
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import Sequence

from .gitutil import _unlink_link, remove_tree, stat_change_ns
from .secretscan import SecretGuard

_REPARSE_POINT = 0x400


def is_junction(path: str | os.PathLike) -> bool:
    if hasattr(os.path, "isjunction"):
        return os.path.isjunction(path)
    if os.name != "nt":  # pragma: no cover
        return False
    try:  # pragma: no cover - Python < 3.12 on Windows
        st = os.lstat(path)
    except OSError:
        return False
    return bool(getattr(st, "st_file_attributes", 0) & _REPARSE_POINT) and not os.path.islink(path)


def is_link(path: str | os.PathLike) -> bool:
    return os.path.islink(path) or is_junction(path)


def matches(path: str, patterns: Sequence[str]) -> bool:
    clean = path.rstrip("/")
    parts = clean.split("/")
    for pattern in patterns:
        pattern = pattern.rstrip("/")
        if fnmatchcase(clean, pattern) or any(fnmatchcase(part, pattern) for part in parts):
            return True
    return False


def safe_rel(rel: str) -> str:
    """Validate a repository-relative POSIX path; raise ValueError otherwise."""
    p = PurePosixPath(rel)
    if (not rel or not p.parts or p.is_absolute() or ".." in p.parts
            or rel.startswith(("/", "\\"))
            or ":" in p.parts[0] or "\\" in rel):
        raise ValueError(f"unsafe path: {rel!r}")
    return p.as_posix()


def _within(path: Path, root: Path) -> bool:
    try:
        common = os.path.commonpath([os.path.normcase(str(path)), os.path.normcase(str(root))])
    except ValueError:
        return False
    return common == os.path.normcase(str(root))


@dataclass
class TransferLog:
    withheld: dict = field(default_factory=dict)        # rel -> reason
    external_links: set = field(default_factory=set)
    unreadable: dict = field(default_factory=dict)      # rel -> error
    unsafe: set = field(default_factory=set)

    def merge(self, other: "TransferLog") -> None:
        self.withheld.update(other.withheld)
        self.external_links |= other.external_links
        self.unreadable.update(other.unreadable)
        self.unsafe |= other.unsafe


class Transfer:
    def __init__(self, repo: Path, guard: SecretGuard, excludes: Sequence[str],
                 allow_external_links: bool = False):
        self.repo = repo.resolve()
        self.guard = guard
        self.excludes = list(excludes)
        self.allow_external_links = allow_external_links

    # ------------------------------------------------------------ helpers
    def _dest(self, root: Path, rel: str, log: TransferLog) -> Path | None:
        """Destination for ``rel`` under ``root``, or None if writing there
        would go through a link or outside ``root``."""
        try:
            rel = safe_rel(rel)
        except ValueError:
            log.unsafe.add(rel)
            return None
        dest = root.joinpath(*rel.split("/"))
        current = root
        for part in rel.split("/")[:-1]:
            current = current / part
            if is_link(current) or (current.exists() and not current.is_dir()):
                log.unsafe.add(rel)
                return None
        absolute = os.path.abspath(dest)
        if absolute.startswith("\\\\.\\"):  # Windows maps NUL, CON, COM1... to devices
            log.unreadable[rel] = "Windows device name (NUL, CON, COM1...): cannot be recreated in a checkout"
            return None
        if not _within(Path(absolute), root):
            log.unsafe.add(rel)
            return None
        return dest

    def _clear(self, dest: Path) -> None:
        if is_link(dest):
            _unlink_link(dest)  # the link itself, never its target
        elif dest.is_file():
            os.unlink(dest)
        elif dest.is_dir():
            remove_tree(dest)

    def link_status(self, src: Path) -> str:
        """'internal' for a relative link that stays inside the repository,
        'external' for any other link or junction, '' for a regular entry."""
        if is_junction(src):
            return "external"
        if not os.path.islink(src):
            return ""
        target = os.readlink(src)
        if os.path.isabs(target) or target.startswith(("\\", "/")):
            return "external"
        resolved = Path(os.path.abspath(os.path.join(os.path.dirname(src), target)))
        return "internal" if _within(resolved, self.repo) else "external"

    # ---------------------------------------------------------- operations
    def copy(self, rel: str, root: Path, log: TransferLog, skip=frozenset()) -> None:
        """Copy working-tree path ``rel`` (file, link or directory) into ``root``,
        leaving out the paths in ``skip`` found inside a copied directory."""
        dest = self._dest(root, rel, log)
        if dest is None:
            return
        src = self.repo.joinpath(*rel.split("/"))
        if not os.path.lexists(src):
            log.unreadable[rel] = "vanished from the working tree after discovery"
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        files: list[tuple[Path, Path, str]] = []
        self._copy_entry(src, dest, rel, log, skip, files)
        if len(files) < 32:
            for entry in files:
                self._copy_file(*entry, log)
            return
        # Installed packages are thousands of small files: most of the time is spent opening them.
        pool = ThreadPoolExecutor(min(8, os.cpu_count() or 1))
        try:
            for _ in pool.map(lambda entry: self._copy_file(*entry, log), files):
                pass
        finally:
            pool.shutdown(cancel_futures=True)  # on Ctrl+C, without copying the rest

    @staticmethod
    def _copy_file(src: Path, dest: Path, rel: str, log: TransferLog) -> None:
        try:
            shutil.copy2(src, dest, follow_symlinks=False)
        except OSError as exc:
            log.unreadable[rel] = exc.strerror or str(exc)

    def make_dir(self, rel: str, root: Path, log: TransferLog) -> None:
        """Create directory ``rel`` (and its parents), empty, under ``root``."""
        dest = self._dest(root, rel, log)
        if dest is not None and not os.path.lexists(dest):
            dest.mkdir(parents=True)

    def delete(self, rel: str, root: Path, log: TransferLog) -> None:
        dest = self._dest(root, rel, log)
        if dest is not None and os.path.lexists(dest):
            self._clear(dest)

    def _copy_entry(self, src: Path, dest: Path, rel: str, log: TransferLog, skip=frozenset(),
                    files: list | None = None) -> None:
        """Copy one entry. With ``files``, regular files are only checked and
        listed there, for the caller to copy once every folder exists."""
        if matches(rel, self.excludes):
            return
        link = self.link_status(src)
        if link:
            if link == "external" and not (self.allow_external_links and os.path.islink(src)):
                log.external_links.add(rel)
                return
            if os.path.lexists(dest):
                self._clear(dest)
            try:
                os.symlink(os.readlink(src), dest, target_is_directory=os.path.isdir(src))
            except OSError as exc:
                log.unreadable[rel] = f"cannot recreate link: {exc.strerror or exc}"
            return
        try:
            mode = os.lstat(src).st_mode
        except OSError as exc:
            log.unreadable[rel] = exc.strerror or str(exc)
            return
        if stat.S_ISDIR(mode):
            reason = self.guard.reason(rel)
            if reason:
                log.withheld[rel] = reason
                return
            # A link in the checkout (e.g. a committed symlink replaced by a real
            # directory locally) must be removed, not followed.
            if is_link(dest) or (os.path.lexists(dest) and not dest.is_dir()):
                self._clear(dest)
            dest.mkdir(exist_ok=True)
            try:
                names = sorted(os.listdir(src))
            except OSError as exc:
                log.unreadable[rel] = exc.strerror or str(exc)
                return
            for name in names:
                child = f"{rel}/{name}"
                if child not in skip:  # copied (or not) as a candidate of its own
                    self._copy_entry(src / name, dest / name, child, log, skip, files)
            return
        if not stat.S_ISREG(mode):
            log.unreadable[rel] = "special file (fifo, socket or device)"
            return
        if src.name == ".git" and _is_gitdir_pointer(src):
            # A nested worktree's pointer to the original repository's git data: copied, a
            # git command run in that folder would change the original repository.
            log.external_links.add(rel)
            return
        reason = self.guard.reason(rel, src)
        if reason:
            log.withheld[rel] = reason
            return
        if os.path.lexists(dest):
            self._clear(dest)  # never write through a link present in the checkout
        if files is None:
            self._copy_file(src, dest, rel, log)
        else:
            files.append((src, dest, rel))


def _stamp(st) -> tuple:
    return (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_nlink,
            st.st_mtime_ns, stat_change_ns(st), getattr(st, "st_file_attributes", 0) & _REPARSE_POINT)


def _digest_bytes(payload: bytes) -> bytes:
    return hashlib.blake2b(payload, digest_size=20).digest()


def _unsafe_expected(st) -> bool:
    return (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1
            or bool(getattr(st, "st_file_attributes", 0) & _REPARSE_POINT))


def atomic_replace(target: Path, payload: bytes, expected, *, label: str,
                   expected_digest: bytes | None = None) -> None:
    """Replace ``target`` atomically, only if it still matches ``expected``.
    ``expected`` is the lstat result read by the caller, or None if absent.
    When given, ``expected_digest`` is the content digest of the existing
    file at the time ``expected`` was read.  Without it the current content
    is fingerprinted before writing so a concurrent in-place edit is still
    detected.  A rename never writes through a link or into a shared inode,
    and the target is re-checked immediately before it is replaced."""
    if expected is not None:
        if _unsafe_expected(expected):
            raise OSError(f"refusing to write {label} to unsafe path: {target}")
        if not expected.st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH):
            raise PermissionError(f"could not write {label}: {target}")
        if expected_digest is None:
            expected_digest = _digest(str(target), expected)
    nofollow = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = None
    tmp = None
    try:
        for _ in range(10):
            candidate = target.with_name(f".{target.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp")
            try:
                fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, 0o666)
                tmp = candidate
                break
            except FileExistsError:
                continue
        if fd is None:
            raise OSError(f"could not write {label}: {target}")
        view = memoryview(payload)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError(f"could not write {label}: {target}")
            view = view[written:]
        opened = os.fstat(fd)
        if opened.st_size != len(payload):
            raise OSError(f"could not write complete {label}: {target}")
        if expected is not None:
            mode = stat.S_IMODE(expected.st_mode)
            fchmod = getattr(os, "fchmod", None)
            if fchmod is not None:
                fchmod(fd, mode)
            else:
                os.chmod(tmp, mode)
        os.close(fd)
        fd = None
        try:
            current = target.lstat()
        except FileNotFoundError:
            current = None
        if expected is None:
            if current is not None:
                raise OSError(f"{label} path appeared while writing: {target}")
            # Publish without clobbering a path that appears after the check.
            # Linking (POSIX and NTFS) or renaming on Windows refuses an
            # existing destination atomically; the temporary name is removed
            # by the finally block below.
            try:
                os.link(tmp, target)
            except FileExistsError:
                raise OSError(f"{label} path appeared while writing: {target}") from None
            except OSError as exc:
                if os.name != "nt":
                    raise
                try:
                    os.rename(tmp, target)
                except FileExistsError:
                    raise OSError(f"{label} path appeared while writing: {target}") from None
                except OSError:
                    raise exc from None
                tmp = None
            return
        else:
            if (current is None or _unsafe_expected(current)
                    or _stamp(current) != _stamp(expected)):
                raise OSError(f"{label} path changed while writing: {target}")
            try:
                unchanged = _digest(str(target), expected) == expected_digest
            except OSError:
                unchanged = False
            if not unchanged:
                raise OSError(f"{label} content changed while writing: {target}")
            try:
                final = target.lstat()
            except FileNotFoundError:
                final = None
            if final is None or _unsafe_expected(final) or _stamp(final) != _stamp(expected):
                raise OSError(f"{label} path changed while writing: {target}")
        os.replace(tmp, target)
        tmp = None
    finally:
        if fd is not None:
            os.close(fd)
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


_READ_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)


def _digest(path: str, expected=None) -> bytes:
    fd = os.open(path, _READ_FLAGS)
    try:
        opened = os.fstat(fd)
        expected_stamp = _stamp(expected) if expected is not None else None
        if (not stat.S_ISREG(opened.st_mode)
                or getattr(opened, "st_file_attributes", 0) & _REPARSE_POINT
                or (expected_stamp is not None and _stamp(opened) != expected_stamp)):
            raise OSError("file changed while being hashed")
        digest = hashlib.blake2b(digest_size=20)
        if expected is not None:
            # The stamp comparison below catches growth, truncation or any
            # replacement, so the expected length can be read without probing EOF.
            remaining = expected.st_size
            while remaining > 0:
                block = os.read(fd, min(1 << 20, remaining))
                if not block:
                    break
                remaining -= len(block)
                digest.update(block)
            if remaining:
                raise OSError("file changed while being hashed")
        else:
            while True:
                block = os.read(fd, 1 << 20)
                if not block:
                    break
                digest.update(block)
        after = os.fstat(fd)
    finally:
        os.close(fd)
    if (getattr(after, "st_file_attributes", 0) & _REPARSE_POINT
            or (expected_stamp is not None and _stamp(after) != expected_stamp)):
        raise OSError("file changed while being hashed")
    return digest.digest()


def snapshot(root: Path) -> dict[str, tuple]:
    """What tells whether ``root`` (key "") or an entry under it changed: type,
    mode, attributes, link target and, for a file, its links, date and content.

    The content is read: dates and sizes miss a write through a hard link or a
    memory map on Windows. Raises OSError for what cannot be read."""
    def common(st) -> tuple:
        return st.st_mode, getattr(st, "st_file_attributes", 0) & 0x7  # read-only, hidden, system

    found: dict[str, tuple] = {"": ("folder", *common(os.lstat(root)))}
    files: list[tuple[str, str]] = []
    stack = [(str(root), "")]
    while stack:
        folder, prefix = stack.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                rel = prefix + entry.name
                # On POSIX the directory entry type is known without a stat;
                # regular files are statted when they are hashed below.
                if os.name != "nt" and entry.is_file(follow_symlinks=False):
                    files.append((rel, entry.path))
                    continue
                st = entry.stat(follow_symlinks=False)
                if entry.is_symlink():
                    found[rel] = ("link", os.readlink(entry.path))
                elif getattr(st, "st_file_attributes", 0) & _REPARSE_POINT:
                    found[rel] = ("reparse point", st.st_mode, st.st_size, st.st_mtime_ns)
                elif stat.S_ISDIR(st.st_mode):
                    found[rel] = ("folder", *common(st))
                    stack.append((entry.path, rel + "/"))
                elif stat.S_ISREG(st.st_mode):
                    files.append((rel, entry.path))
                else:
                    found[rel] = ("special", st.st_mode)

    def read(item: tuple[str, str]) -> tuple:
        st = os.lstat(item[1])
        if (not stat.S_ISREG(st.st_mode)
                or getattr(st, "st_file_attributes", 0) & _REPARSE_POINT):
            raise OSError("file changed type while snapshotting")
        return "file", *common(st), st.st_size, st.st_nlink, st.st_mtime_ns, _digest(item[1], st)

    def read_batch(batch: list[tuple[str, str]]) -> list[tuple[str, tuple]]:
        return [(rel, read((rel, path))) for rel, path in batch]

    # Submit a bounded number of batches instead of one future per file:
    # installed packages can hold thousands of tiny files.
    batches = [files[i:i + 64] for i in range(0, len(files), 64)]
    with ThreadPoolExecutor(min(8, os.cpu_count() or 1)) as pool:
        for batch in pool.map(read_batch, batches):
            for rel, state in batch:
                found[rel] = state
    return found


class Parking:
    """Keeps large copied folders (`node_modules`) between experiments.

    Copying thousands of files again for each experiment can take far longer
    than the command. A folder copied whole is moved out of the checkout after
    the command. When a later experiment needs it, it is compared entry by
    entry with its state right after the copy, and repaired from the original:
    what the command added is removed, what it changed or removed is copied
    again. Any doubt discards the folder."""

    MIN_ENTRIES = 50

    def __init__(self, folder: Path, transfer: Transfer):
        self.folder, self.transfer = folder, transfer
        self._parked: dict[str, tuple[Path, dict]] = {}
        self._placed: dict[str, dict] = {}
        self._count = 0

    def copy(self, rel: str, root: Path, log: TransferLog, skip=frozenset()) -> None:
        """Same result as Transfer.copy."""
        parked, state = self._parked.pop(rel, (None, None))
        dest = self.transfer._dest(root, rel, TransferLog())
        new = dest is not None and not os.path.lexists(dest)
        if parked is not None:
            try:
                intact = new and self._repair(rel, parked, state, skip)
            except OSError:
                intact = False
            if intact:
                try:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    os.rename(parked, dest)
                    self._placed[rel] = state
                    return
                except OSError:
                    pass
            remove_tree(parked)
        self.transfer.copy(rel, root, log, skip)
        if new and not is_link(dest) and dest.is_dir():
            try:
                state = snapshot(dest)
            except OSError:
                return
            if len(state) >= self.MIN_ENTRIES:
                self._placed[rel] = state

    def take_back(self, root: Path) -> None:
        """Move the folders placed in ``root`` out of it, as the command left them."""
        placed, self._placed = self._placed, {}
        for rel, state in placed.items():
            dest = self.transfer._dest(root, rel, TransferLog())
            if dest is None or is_link(dest) or not dest.is_dir():
                continue
            self._count += 1
            parked = self.folder / f"p{self._count:03d}"
            try:
                self.folder.mkdir(exist_ok=True)
                os.rename(dest, parked)
            except OSError:  # a file still in use: the checkout is cleaned as usual
                continue
            self._parked[rel] = (parked, state)

    def forget(self) -> None:
        self._placed = {}

    def _repair(self, rel: str, parked: Path, state: dict, skip) -> bool:
        """Bring ``parked`` back to ``state``. False if that is not certain."""
        now = snapshot(parked)
        if now == state:
            return True
        if now[""] != state[""]:
            return False
        done: list[str] = []
        log = TransferLog()
        for path in sorted({p for p in (*now, *state) if now.get(p) != state.get(p)}):
            if any(path.startswith(top + "/") for top in done):
                continue  # handled with its folder
            target = parked.joinpath(*path.split("/"))
            if os.name == "nt" and now.get(path, ("",))[0] == "file":
                os.chmod(target, stat.S_IWRITE | stat.S_IREAD)  # Windows keeps read-only files
            if os.path.lexists(target) and not remove_tree(target):
                return False
            if path in state:
                name = f"{rel}/{path}"
                self.transfer._copy_entry(self.transfer.repo.joinpath(*name.split("/")), target, name, log, skip)
            done.append(path)
        return snapshot(parked) == state


def _is_gitdir_pointer(path: Path) -> bool:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        return os.read(fd, 8) == b"gitdir: "
    except OSError:
        return False
    finally:
        os.close(fd)


def change_time_ns(path, st: os.stat_result):
    """Time of the last change to a file's content or metadata, or None.

    POSIX: st_ctime. Windows: the NTFS ChangeTime (st_ctime there is the
    creation time), read with GetFileInformationByHandleEx(FileBasicInfo)."""
    if os.name != "nt":
        return st.st_ctime_ns
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        k32.GetFileInformationByHandleEx.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
                                                     wintypes.DWORD)
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        info = (ctypes.c_int64 * 5)()  # FILE_BASIC_INFO: 4 times + attributes (padded)
        # FILE_READ_ATTRIBUTES, share read/write/delete, OPEN_EXISTING,
        # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT
        handle = k32.CreateFileW(str(path), 0x80, 7, None, 3, 0x02000000 | 0x00200000, None)
        if handle in (None, wintypes.HANDLE(-1).value):
            return None
        try:
            if not k32.GetFileInformationByHandleEx(handle, 0, info, ctypes.sizeof(info)):
                return None
        finally:
            k32.CloseHandle(handle)
        # ChangeTime counts 100 ns units since 1601; convert to the Unix epoch
        # of st_mtime_ns and time.time_ns(), which it is compared with.
        return (info[3] - 116_444_736_000_000_000) * 100
    except (OSError, AttributeError, ImportError):
        return None
