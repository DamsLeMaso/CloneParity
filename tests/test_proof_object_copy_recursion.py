"""Object-copy checkout must fall back on recursion limits."""
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.proof import _make_checkout


class ObjectCopyRecursionTests(unittest.TestCase):
    def test_recursion_error_removes_partial_checkout_before_fallback(self):
        seed, dest = Path("seed"), Path("dest")
        with patch("cloneparity.proof._copy_checkout_objects", side_effect=RecursionError), \
             patch("cloneparity.proof.remove_tree", return_value=True) as remove, \
             patch("cloneparity.proof._checkout") as checkout:
            self.assertEqual(_make_checkout(seed, dest, "commit", True), "transport_fallback")
            remove.assert_called_once_with(dest)
            checkout.assert_called_once_with(seed, dest, "commit")

    def test_recursion_error_does_not_fallback_if_cleanup_fails(self):
        from cloneparity.engine import UsageError
        with patch("cloneparity.proof._copy_checkout_objects", side_effect=RecursionError), \
             patch("cloneparity.proof.remove_tree", return_value=False), \
             patch("cloneparity.proof._checkout") as checkout:
            with self.assertRaises(UsageError):
                _make_checkout(Path("seed"), Path("dest"), "commit", True)
            checkout.assert_not_called()
