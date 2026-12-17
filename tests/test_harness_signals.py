import ast
import unittest
from cloneparity.harness_signals import signals, truth


def kinds(source):
    return [kind for node in ast.walk(ast.parse(source)) for kind, _ in signals(node)]


class SignalTests(unittest.TestCase):
    def test_constant_and_short_circuit_assertions(self):
        self.assertCountEqual(kinds('assert x or True\nassert 1 == 1\nassert not False\n'),
                              ['tautological_condition'] * 3 + ['identical_assertion_operands'])
        self.assertEqual(kinds('assert x and True\nassert 1 != 1\nassert x == 1\n'), [])

    def test_same_operands_not_repeated_calls(self):
        self.assertEqual(kinds('assert actual == actual\nself.assertEqual(x,x)\nassert f() == f()\n'),
                         ['identical_assertion_operands'] * 2)

    def test_assert_methods(self):
        self.assertEqual(kinds('self.assertTrue(True)\nself.assertFalse(False)\nself.assertIsNone(None)\n'),
                         ['tautological_condition'] * 3)

    def test_swallowed_exception_and_broad_expectation(self):
        source = 'try:\n f()\nexcept AssertionError:\n pass\nwith pytest.raises(Exception):\n f()\n'
        self.assertCountEqual(kinds(source), ['swallowed_exception', 'broad_exception_expectation'])
        self.assertEqual(kinds('try:\n f()\nexcept ValueError:\n raise\n'), [])

    def test_mock_overrides_are_only_review_signals(self):
        self.assertCountEqual(kinds('x = Mock()\nx.return_value = True\nmonkeypatch.setattr(m,"x",1)\n'),
                              ['mock_or_patch_call', 'mock_or_patch_call', 'mock_result_override'])

    def test_disabled_branch_and_early_return(self):
        self.assertCountEqual(kinds('def test_a():\n return\n assert x\n if False:\n  assert y\n'),
                              ['return_before_check', 'disabled_check_branch'])
        self.assertEqual(kinds('def test_a():\n assert x\n return\n'), [])

    def test_unknown_expressions_are_not_executed(self):
        self.assertIsNone(truth(ast.parse('dangerous_call()', mode='eval').body))
        self.assertIsNone(truth(ast.parse('1 < "x"', mode='eval').body))
        self.assertIsNone(truth(ast.parse('x or y', mode='eval').body))
