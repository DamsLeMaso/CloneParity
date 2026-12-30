import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.gitutil import GitError, local_checkout_config


class LocalCheckoutConfigTests(unittest.TestCase):
    def test_inspection_failure_is_not_empty_config(self):
        with patch("cloneparity.gitutil.git", side_effect=GitError("inspection failed")) as run:
            with self.assertRaises(GitError):
                local_checkout_config(Path("."))
            run.assert_called_once_with(["config", "--local", "--name-only", "--list"], Path("."))

    def test_filters_and_deduplicates(self):
        with patch("cloneparity.gitutil.git", return_value="user.name\nfilter.foo.clean\ncore.autocrlf\nfilter.foo.clean\n"):
            self.assertEqual(local_checkout_config(Path(".")), ["core.autocrlf", "filter.foo.clean"])
