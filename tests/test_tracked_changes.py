import subprocess
import tempfile
import unittest
from pathlib import Path

from cloneparity.gitutil import GitError, tracked_changes


class TrackedChangesTests(unittest.TestCase):
    def test_rename_reports_both_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args):
                subprocess.check_call(["git", *args], cwd=root)
            git("init", "-q")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            git("config", "status.renames", "true")
            (root / "old name.txt").write_text("fixture", encoding="utf-8")
            git("add", ".")
            git("commit", "-qm", "fixture")
            self.assertEqual(tracked_changes(root), [])
            git("mv", "old name.txt", "new name.txt")
            self.assertCountEqual(tracked_changes(root), ["old name.txt", "new name.txt"])

    def test_git_failure_is_not_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.check_call(["git", "init", "-q"], cwd=root)
            (root / ".git" / "index").write_bytes(b"corrupt index")
            with self.assertRaises(GitError):
                tracked_changes(root)
