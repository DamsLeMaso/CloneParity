import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, is_shallow


class ShallowInspectionTests(unittest.TestCase):
    def test_valid_results(self):
        for output, expected in (("true\n", True), ("false\n", False)):
            with self.subTest(output=output), patch("cloneparity.gitutil.git", return_value=output) as call:
                self.assertIs(is_shallow(Path(".")), expected)
                call.assert_called_once_with(["rev-parse", "--is-shallow-repository"], Path("."))

    def test_unexpected_output(self):
        for output in ("", "unknown", "true\nfalse"):
            with self.subTest(output=output), patch("cloneparity.gitutil.git", return_value=output):
                with self.assertRaises(GitError):
                    is_shallow(Path("."))

    def test_non_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(GitError):
                is_shallow(Path(directory))
