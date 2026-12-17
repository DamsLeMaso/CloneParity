"""Conservative AST review hints. No evaluation of candidate code."""
from __future__ import annotations

import ast

BROAD = {"Exception", "BaseException", "AssertionError"}
MOCK_CALLS = {"Mock", "MagicMock", "AsyncMock", "patch", "patch_object", "create_autospec"}
SAME_CHECKS = {"assertEqual", "assertEquals", "assertIs", "assertAlmostEqual",
               "assertSequenceEqual", "assertListEqual", "assertDictEqual", "assertSetEqual",
               "assertTupleEqual", "assert_equal", "assert_array_equal", "assert_allclose"}


def name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def truth(node):
    """Known truth value if a supported expression finishes normally, else None."""
    if isinstance(node, ast.Constant):
        return bool(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        inner = truth(node.operand)
        return None if inner is None else not inner
    if isinstance(node, ast.BoolOp):
        parts = [truth(part) for part in node.values]
        if isinstance(node.op, ast.Or):
            return True if True in parts else False if all(x is False for x in parts) else None
        if isinstance(node.op, ast.And):
            return False if False in parts else True if all(x is True for x in parts) else None
    if (isinstance(node, ast.Compare) and len(node.ops) == 1
            and isinstance(node.left, ast.Constant) and isinstance(node.comparators[0], ast.Constant)):
        left, right, op = node.left.value, node.comparators[0].value, node.ops[0]
        try:
            if isinstance(op, ast.Eq):
                return left == right
            if isinstance(op, ast.NotEq):
                return left != right
            if isinstance(op, ast.Lt):
                return left < right
            if isinstance(op, ast.LtE):
                return left <= right
            if isinstance(op, ast.Gt):
                return left > right
            if isinstance(op, ast.GtE):
                return left >= right
        except TypeError:
            return None
    return None


def same_operand(left, right):
    # Restrict to simple names and literals; repeated function calls can differ.
    return (isinstance(left, (ast.Name, ast.Constant)) and type(left) is type(right)
            and ast.dump(left, include_attributes=False) == ast.dump(right, include_attributes=False))


def _broad(node):
    return node is None or name(node) in BROAD or (
        isinstance(node, ast.Tuple) and any(name(item) in BROAD for item in node.elts))


def _empty_handler(body):
    return all(isinstance(item, ast.Pass) or
               isinstance(item, ast.Return) and (item.value is None or isinstance(item.value, ast.Constant)) or
               isinstance(item, ast.Expr) and isinstance(item.value, ast.Constant) for item in body)


def _direct_check(node):
    return isinstance(node, ast.Assert) or (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
            and (name(node.value.func).startswith("assert") or name(node.value.func) in {"fail", "raises"}))


def signals(node):
    """Yield (category, AST anchor) for local review hints, never a verdict."""
    if isinstance(node, ast.Assert):
        cond = node.test
        if truth(cond) is True and not isinstance(cond, ast.Constant):
            yield "tautological_condition", cond
        if (isinstance(cond, ast.Compare) and len(cond.ops) == 1
                and isinstance(cond.ops[0], (ast.Eq, ast.Is, ast.LtE, ast.GtE))
                and same_operand(cond.left, cond.comparators[0])):
            yield "identical_assertion_operands", cond
    elif isinstance(node, ast.Call):
        fn = name(node.func)
        args = node.args
        if fn in SAME_CHECKS and len(args) >= 2 and same_operand(args[0], args[1]):
            yield "identical_assertion_operands", node
        if args and ((fn == "assertTrue" and truth(args[0]) is True) or
                     (fn == "assertFalse" and truth(args[0]) is False) or
                     (fn == "assertIsNone" and isinstance(args[0], ast.Constant) and args[0].value is None) or
                     (fn == "assertIsNotNone" and isinstance(args[0], ast.Constant) and args[0].value is not None)):
            yield "tautological_condition", args[0]
        if fn in MOCK_CALLS or (isinstance(node.func, ast.Attribute) and
                (name(node.func.value) in {"monkeypatch", "mocker", "patch"} or
                 fn in {"setattr", "setitem"} and name(node.func.value) == "monkeypatch")):
            yield "mock_or_patch_call", node
        if fn in {"suppress", "raises", "assertRaises", "assertRaisesRegex"} and args and _broad(args[0]):
            yield "broad_exception_expectation", node
    elif isinstance(node, ast.ExceptHandler) and _broad(node.type) and _empty_handler(node.body):
        yield "swallowed_exception", node
    elif isinstance(node, (ast.Assign, ast.AnnAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if any(isinstance(target, ast.Attribute) and target.attr in {"return_value", "side_effect"} for target in targets):
            yield "mock_result_override", node
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
        later_check = False
        for item in reversed(node.body):
            if isinstance(item, ast.Return) and later_check:
                yield "return_before_check", item
            if _direct_check(item):
                later_check = True
    elif isinstance(node, ast.If) and truth(node.test) is False and any(_direct_check(item) for item in node.body):
        yield "disabled_check_branch", node.test
