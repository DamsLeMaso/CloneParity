"""Git state paths with newlines must not be split or stripped."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from cloneparity.gitutil import git_state


@unittest.skipIf(os.name == "nt", "Windows forbids newline in file names")
class GitStatePathTests(unittest.TestCase):
    def make_repo(self, root):
        root.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "-c", "user.name=Fixture",
                        "-c", "user.email=fixture@example.invalid", "commit",
                        "--allow-empty", "-qm", "fixture"], check=True)

    def test_hooks_path_ending_in_newline_is_inspected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            self.make_repo(root)
            hooks = root / "hooks\n"
            hooks.mkdir()
            subprocess.run(["git", "-C", str(root), "config", "core.hooksPath", "hooks\n"],
                           check=True)
            hook = hooks / "pre-commit"
            hook.write_bytes(b"exit 0\n")
            before = git_state(root)
            hook.write_bytes(b"exit 1\n")
            self.assertNotEqual(before, git_state(root))

    def test_absolute_hooks_path_with_newlines_in_repository_name(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo\nwith\nnewlines"
            self.make_repo(root)
            hooks = root / "hooks\nwith\nnewlines"
            hooks.mkdir()
            subprocess.run(["git", "-C", str(root), "config", "core.hooksPath", str(hooks)],
                           check=True)
            hook = hooks / "pre-commit"
            hook.write_bytes(b"first\n")
            before = git_state(root)
            hook.write_bytes(b"second\n")
            self.assertNotEqual(before, git_state(root))
