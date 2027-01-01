"""Unreadable Git metadata must not look absent."""
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cloneparity.gitutil import _metadata_stamp, git_state, stat_change_ns

NAMES = ("HEAD", "shallow", "hooks", "info")
COMBINED = ["rev-parse", *(a for n in NAMES for a in ("--git-path", n))]


def stat_view(st, **changes):
    values = {name: getattr(st, name, 0) for name in
              ("st_dev", "st_ino", "st_mode", "st_size", "st_nlink",
               "st_mtime_ns", "st_ctime_ns")}
    values["st_file_attributes"] = getattr(st, "st_file_attributes", 0)
    values.update(changes)
    return SimpleNamespace(**values)


def fake_git(args, cwd, check=True):
    if args == COMBINED:
        return "".join(f".git/{name}\n" for name in NAMES)
    return ""


class GitStateMetadataTests(unittest.TestCase):
    def test_unreadable_shallow_boundary(self):
        with patch("cloneparity.gitutil.git", return_value="shallow"), \
                patch.object(Path, "read_bytes", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                git_state(Path("."))

    def test_unreadable_metadata_directory(self):
        with patch("cloneparity.gitutil.git", return_value="metadata"), \
                patch.object(Path, "read_bytes", side_effect=FileNotFoundError), \
                patch("cloneparity.gitutil.os.scandir", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                git_state(Path("."))

    def test_missing_metadata_is_allowed(self):
        with patch("cloneparity.gitutil.git", return_value="metadata"), \
                patch.object(Path, "read_bytes", side_effect=FileNotFoundError), \
                patch("cloneparity.gitutil.os.scandir", side_effect=FileNotFoundError):
            self.assertEqual(len(git_state(Path("."))), 64)

    def test_windows_stamp_reads_ntfs_change_time_for_path_and_handle(self):
        values = dict(st_dev=1, st_ino=2, st_mode=stat.S_IFREG | 0o644,
                      st_size=3, st_nlink=1, st_mtime_ns=4, st_file_attributes=0)
        path_st = SimpleNamespace(st_ctime_ns=100, st_birthtime_ns=100, **values)
        # On Windows path stat copies CreationTime into st_ctime, while
        # fstat may report NTFS ChangeTime there; neither is reliable across
        # both calls, so the real ChangeTime is read from a handle.
        handle_st = SimpleNamespace(st_ctime_ns=200, st_birthtime_ns=100, **values)
        changed_st = SimpleNamespace(st_ctime_ns=200, st_birthtime_ns=101, **values)
        with patch("cloneparity.gitutil.os", SimpleNamespace(name="nt")), \
                patch("cloneparity.gitutil._nt_path_change_time_ns", return_value=300) as path_change, \
                patch("cloneparity.gitutil._nt_fd_change_time_ns", return_value=300) as fd_change:
            self.assertEqual(stat_change_ns(path_st, path="p"), 300)
            path_change.assert_called_once_with("p")
            self.assertEqual(stat_change_ns(handle_st, fd=7), 300)
            fd_change.assert_called_once_with(7)
            self.assertEqual(_metadata_stamp(path_st, path="p"),
                             _metadata_stamp(handle_st, fd=7))
            with patch("cloneparity.gitutil._nt_fd_change_time_ns", return_value=301):
                self.assertNotEqual(_metadata_stamp(path_st, path="p"),
                                    _metadata_stamp(handle_st, fd=7))
        with patch("cloneparity.gitutil.os", SimpleNamespace(name="nt")), \
                patch("cloneparity.gitutil._nt_path_change_time_ns", return_value=None), \
                patch("cloneparity.gitutil._nt_fd_change_time_ns", return_value=None):
            self.assertEqual(stat_change_ns(path_st), 100)
            self.assertEqual(stat_change_ns(changed_st), 101)
        with patch("cloneparity.gitutil.os", SimpleNamespace(name="posix")):
            self.assertEqual(stat_change_ns(handle_st), 200)

    def test_windows_path_reparse_check_reads_attributes_without_following(self):
        import ctypes
        from ctypes import wintypes
        from cloneparity import gitutil

        class FakeKernel32:
            def __init__(self, attributes):
                self.attributes = attributes
                self.flags = None
                self.info_class = None
                self.closed = None

            def CreateFileW(self, path, access, share, sa, disposition, flags, template):
                self.flags = flags
                return 1234

            def GetFileInformationByHandleEx(self, handle, cls, buf, size):
                self.info_class = (cls, size)
                buf[0] = self.attributes
                return 1

            def CloseHandle(self, handle):
                self.closed = handle

        for attributes, expected in ((0x400, True), (0x80, False)):
            fake = FakeKernel32(attributes)
            with patch("cloneparity.gitutil.os",
                       SimpleNamespace(name="nt", fsdecode=os.fsdecode)), \
                    patch("cloneparity.gitutil._nt_api",
                          return_value=(ctypes, wintypes, fake)):
                self.assertIs(gitutil._path_is_reparse("p"), expected)
            self.assertEqual(fake.flags, 0x02000000 | 0x00200000)
            self.assertEqual(fake.info_class, (9, 8))
            self.assertEqual(fake.closed, 1234)
        with patch("cloneparity.gitutil.os", SimpleNamespace(name="posix")):
            self.assertFalse(gitutil._path_is_reparse("p"))

    def test_windows_change_time_uses_unix_epoch_nanoseconds(self):
        import ctypes
        from cloneparity import gitutil

        info = (ctypes.c_int64 * 5)()
        handle = object()

        class FakeKernel32:
            def GetFileInformationByHandleEx(self, got, cls, buf, size):
                self.seen = (got, cls, size)
                buf[3] = gitutil._NT_EPOCH_OFFSET + 123
                return 1

        fake = FakeKernel32()
        with patch("cloneparity.gitutil._nt_api", return_value=(ctypes, None, fake)):
            self.assertEqual(gitutil._nt_file_change_time_ns(handle), 12300)
        self.assertEqual(fake.seen[0], handle)


class GitStateReadIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "repo"
        self.git = self.root / ".git"
        self.git.mkdir(parents=True)
        self.head = self.git / "HEAD"
        self.head.write_bytes(b"ref: refs/heads/main\n")

    def state(self):
        with patch("cloneparity.gitutil.git", side_effect=fake_git):
            return git_state(self.root)

    def test_head_permission_error_is_not_absent(self):
        real_open = os.open

        def deny(path, flags, *args, **kwargs):
            if Path(path) == self.head:
                raise PermissionError("denied")
            return real_open(path, flags, *args, **kwargs)

        with patch("cloneparity.gitutil.git", side_effect=fake_git), \
                patch("cloneparity.gitutil.os.open", side_effect=deny):
            with self.assertRaises(PermissionError):
                git_state(self.root)

    def test_head_open_vanishing_after_lstat_is_not_absent(self):
        real_open = os.open

        def vanish(path, flags, *args, **kwargs):
            if Path(path) == self.head:
                raise FileNotFoundError("vanished")
            return real_open(path, flags, *args, **kwargs)

        with patch("cloneparity.gitutil.git", side_effect=fake_git), \
                patch("cloneparity.gitutil.os.open", side_effect=vanish):
            with self.assertRaises(OSError):
                git_state(self.root)

    def test_broken_head_symlink_is_not_absent(self):
        missing = self.root / "missing-head"
        try:
            self.head.unlink()
            self.head.symlink_to(missing)
        except OSError:
            self.skipTest("symlinks unavailable")
        with self.assertRaises(OSError):
            self.state()

    def test_head_symlink_to_outside_file_is_refused(self):
        outside = self.root / "outside.txt"
        outside.write_bytes(b"ref: refs/heads/outside\n")
        try:
            self.head.unlink()
            self.head.symlink_to(outside)
        except OSError:
            self.skipTest("symlinks unavailable")
        with self.assertRaises(OSError):
            self.state()
        self.assertEqual(outside.read_bytes(), b"ref: refs/heads/outside\n")

    def test_head_reparse_point_on_handle_is_refused(self):
        real_fstat = os.fstat

        def lying_fstat(fd):
            st = real_fstat(fd)
            if Path(f"/proc/self/fd/{fd}").resolve() == self.head:
                return stat_view(st, st_file_attributes=0x400)
            return st

        if not Path("/proc/self/fd").exists():
            self.skipTest("requires /proc/self/fd")
        with patch("cloneparity.gitutil.git", side_effect=fake_git), \
                patch("cloneparity.gitutil.os.fstat", side_effect=lying_fstat):
            with self.assertRaises(OSError):
                git_state(self.root)

    def test_head_change_during_read_is_refused(self):
        real_fstat = os.fstat
        calls = [0]

        def changing_fstat(fd):
            st = real_fstat(fd)
            calls[0] += 1
            if calls[0] == 2:
                return stat_view(st, st_mtime_ns=st.st_mtime_ns + 1)
            return st

        with patch("cloneparity.gitutil.git", side_effect=fake_git), \
                patch("cloneparity.gitutil.os.fstat", side_effect=changing_fstat):
            with self.assertRaises(OSError):
                git_state(self.root)

    def test_hard_linked_head_is_refused(self):
        outside = self.root / "outside-head"
        outside.write_bytes(b"ref: refs/heads/outside\n")
        try:
            self.head.unlink()
            os.link(outside, self.head)
        except OSError:
            self.skipTest("hard links unavailable")
        with self.assertRaises(OSError):
            self.state()

    def test_hooks_symlink_folder_is_refused(self):
        outside = self.root / "outside-hooks"
        outside.mkdir()
        (outside / "pre-commit").write_bytes(b"exit 0\n")
        hooks = self.git / "hooks"
        try:
            hooks.symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("symlinks unavailable")
        with self.assertRaises(OSError):
            self.state()

    def test_hooks_folder_vanishing_after_lstat_is_not_absent(self):
        hooks = self.git / "hooks"
        hooks.mkdir()
        with patch("cloneparity.gitutil.git", side_effect=fake_git), \
                patch("cloneparity.gitutil.os.scandir", side_effect=FileNotFoundError):
            with self.assertRaises(OSError):
                git_state(self.root)

    def test_hard_linked_hook_is_refused(self):
        hooks = self.git / "hooks"
        hooks.mkdir()
        outside = self.root / "outside-hook"
        outside.write_bytes(b"exit 0\n")
        try:
            os.link(outside, hooks / "pre-commit")
        except OSError:
            self.skipTest("hard links unavailable")
        with self.assertRaises(OSError):
            self.state()

    def test_head_reparse_point_on_handle_is_refused_portably(self):
        real_open = os.open
        real_fstat = os.fstat
        head_fds = []

        def tracking_open(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if Path(path) == self.head:
                head_fds.append(fd)
            return fd

        def lying_fstat(fd):
            st = real_fstat(fd)
            if fd in head_fds:
                return stat_view(st, st_file_attributes=0x400)
            return st

        with patch("cloneparity.gitutil.os.open", side_effect=tracking_open), \
                patch("cloneparity.gitutil.os.fstat", side_effect=lying_fstat):
            with self.assertRaises(OSError):
                self.state()

    def test_head_directory_is_refused(self):
        self.head.unlink()
        self.head.mkdir()
        with self.assertRaises(OSError):
            self.state()

    def test_hooks_reparse_folder_is_refused(self):
        hooks = self.git / "hooks"
        hooks.mkdir()
        real_lstat = Path.lstat

        def lying_lstat(path, *args, **kwargs):
            st = real_lstat(path, *args, **kwargs)
            if path == hooks:
                return stat_view(st, st_file_attributes=0x400)
            return st

        with patch.object(Path, "lstat", lying_lstat):
            with self.assertRaises(OSError):
                self.state()

    def test_hook_change_at_final_lstat_is_refused(self):
        hooks = self.git / "hooks"
        hooks.mkdir()
        hook = hooks / "pre-commit"
        hook.write_bytes(b"exit 0\n")
        real_lstat = os.lstat

        def lying_lstat(path, *args, **kwargs):
            st = real_lstat(path, *args, **kwargs)
            if Path(path) == hook:
                return stat_view(st, st_mtime_ns=st.st_mtime_ns + 1)
            return st

        with patch("cloneparity.gitutil.os.lstat", side_effect=lying_lstat):
            with self.assertRaises(OSError):
                self.state()


if __name__ == "__main__":
    unittest.main()
