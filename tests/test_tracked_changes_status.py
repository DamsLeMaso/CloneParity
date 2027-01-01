import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, tracked_changes


class TrackedChangesTests(unittest.TestCase):
    def test_status_failure_is_not_clean(self):
        with patch("cloneparity.gitutil.git", side_effect=GitError("status failed")) as run:
            with self.assertRaises(GitError):
                tracked_changes(Path("."))
            self.assertNotEqual(run.call_args.kwargs.get("check"), False)

    def test_rename_detection_disabled(self):
        with patch("cloneparity.gitutil.git", return_value="D  old.py\0A  new.py\0") as run:
            self.assertEqual(tracked_changes(Path(".")), ["old.py", "new.py"])
            self.assertIn("--no-renames", run.call_args.args[0])
