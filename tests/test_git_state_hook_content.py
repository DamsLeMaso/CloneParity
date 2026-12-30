import os
import subprocess
import tempfile
import unittest
from pathlib import Path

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
