import unittest
from unittest.mock import patch

from cloneparity.gitutil import remove_tree


class CleanupBackoffTests(unittest.TestCase):
    def test_no_sleep_after_final_failed_attempt(self):
        with patch("cloneparity.gitutil.os.path.lexists", return_value=True), \
             patch("cloneparity.gitutil._is_link", return_value=True), \
             patch("cloneparity.gitutil._unlink_link", side_effect=OSError), \
             patch("cloneparity.gitutil.time.sleep") as sleep:
            self.assertFalse(remove_tree("fixture", attempts=1))
            sleep.assert_not_called()

    def test_sleep_between_attempts(self):
        with patch("cloneparity.gitutil.os.path.lexists", return_value=True), \
             patch("cloneparity.gitutil._is_link", return_value=True), \
             patch("cloneparity.gitutil._unlink_link", side_effect=OSError), \
             patch("cloneparity.gitutil.time.sleep") as sleep:
            self.assertFalse(remove_tree("fixture", attempts=2))
            sleep.assert_called_once_with(0.2)
