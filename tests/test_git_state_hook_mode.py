"""Git state must detect hook permission changes."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from cloneparity.gitutil import git_state


@unittest.skipIf(os.name == "nt", "POSIX executable permission bits required")
class HookModeTests(unittest.TestCase):
    def test_hook_chmod_changes_git_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "-c", "user.name=Fixture", "-c",
                            "user.email=fixture@example.invalid", "commit",
                            "--allow-empty", "-qm", "fixture"], cwd=root, check=True)
            hook = root / ".git" / "hooks" / "pre-commit"
            hook.parent.mkdir(exist_ok=True)
            hook.write_bytes(b"#!/bin/sh\nexit 0\n")
            hook.chmod(0o644)
            before = hook.stat()
            initial = git_state(root)
            self.assertEqual(initial, git_state(root))
            hook.chmod(0o755)
            self.assertEqual(before.st_mtime_ns, hook.stat().st_mtime_ns)
            self.assertNotEqual(initial, git_state(root))
            hook.chmod(0o644)
            self.assertEqual(initial, git_state(root))
