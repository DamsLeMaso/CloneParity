"""A predicate that already passes on the empty set has [] as its 1-minimal subset."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.reduce import ddmin, minimize


class ReduceEmptySubsetTests(unittest.TestCase):
    def test_ddmin_returns_empty_when_empty_set_passes(self):
        self.assertEqual(ddmin(list("abc"), lambda subset: True), [])
        self.assertEqual(ddmin([1], lambda subset: len(subset) <= 1), [])
        self.assertEqual(ddmin([], lambda subset: True), [])

    def test_minimize_returns_empty_when_empty_set_passes(self):
        self.assertEqual(minimize(list("abc"), lambda subset: True), [])
        self.assertEqual(minimize(range(8), lambda subset: len(subset) <= 2), [])
        self.assertEqual(minimize([], lambda subset: True), [])

    def test_empty_subset_predicate_is_still_minimal_with_extra_items(self):
        # Non-monotone: the full set and the empty set pass, but a singleton fails.
        passes = lambda subset: 2 not in subset or len(subset) == 3
        self.assertTrue(passes([1, 2, 3]))
        self.assertTrue(passes([]))
        self.assertFalse(passes([2]))
        self.assertEqual(ddmin([1, 2, 3], passes), [])
        self.assertEqual(minimize([1, 2, 3], passes), [])


if __name__ == "__main__":
    unittest.main()
