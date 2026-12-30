import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import git_state


class GitStateContentTests(unittest.TestCase):
    def test_hook_content_change_with_preserved_mtime(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(["git", "-C", str(root), "-c", "user.name=Fixture",
                            "-c", "user.email=fixture@example.invalid", "commit",
                            "--allow-empty", "-qm", "fixture"], check=True)
            hook = root / ".git" / "hooks" / "pre-commit"
            hook.write_bytes(b"first")
            stamp = hook.stat()
            before = git_state(root)
            hook.write_bytes(b"other")
            os.utime(hook, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertNotEqual(before, git_state(root))

    def test_hook_replaced_while_reading_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(["git", "-C", str(root), "-c", "user.name=Fixture",
                            "-c", "user.email=fixture@example.invalid", "commit",
                            "--allow-empty", "-qm", "fixture"], check=True)
            hook = root / ".git" / "hooks" / "pre-commit"
            hook.write_bytes(b"first")
            outside = root / "outside"
            outside.write_bytes(b"secret")
            probe = root / "probe"
            try:
                probe.symlink_to(outside)
                probe.unlink()
            except OSError:
                self.skipTest("symlinks unavailable")
            real_open = os.open
            replaced = False

            def swap(path, flags, *args, **kwargs):
                nonlocal replaced
                if not replaced and Path(path) == hook:
                    replaced = True
                    hook.unlink()
                    hook.symlink_to(outside)
                return real_open(path, flags, *args, **kwargs)

            with patch("cloneparity.gitutil.os.open", side_effect=swap):
                with self.assertRaises(OSError):
                    git_state(root)
            self.assertTrue(replaced)

    def test_hook_symlink_target_change_is_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(["git", "-C", str(root), "-c", "user.name=Fixture",
                            "-c", "user.email=fixture@example.invalid", "commit",
                            "--allow-empty", "-qm", "fixture"], check=True)
            hook = root / ".git" / "hooks" / "pre-commit"
            first, second = root / "a.sh", root / "b.sh"
            first.write_bytes(b"exit 0\n")
            second.write_bytes(b"exit 1\n")
            try:
                hook.symlink_to(first)
                link_stat = hook.lstat()
                before = git_state(root)
                hook.unlink()
                hook.symlink_to(second)
                try:
                    os.utime(hook, ns=(link_stat.st_atime_ns, link_stat.st_mtime_ns),
                             follow_symlinks=False)
                except (NotImplementedError, OSError):
                    pass
            except OSError:
                self.skipTest("symlinks unavailable")
            self.assertNotEqual(before, git_state(root))
