"""Post-command Git inspection failures must invalidate proof evidence."""
import ast
import unittest
from pathlib import Path

from cloneparity import proof
from cloneparity.gitutil import GitError


class RevalidationErrorTests(unittest.TestCase):
    def test_post_command_capture_handles_git_error(self):
        # Exercise the actual exception handler without launching a checkout.
        tree = ast.parse(Path(proof.__file__).read_text(encoding="utf-8"))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_prove")
        block = next(n for n in ast.walk(fn) if isinstance(n, ast.Try)
                     and any(isinstance(s, ast.Assign) and
                             any(isinstance(t, ast.Name) and t.id == "stable" for t in s.targets)
                             for s in n.body))
        def fail(*args):
            raise GitError("inspection failed")
        env = dict(vars(proof), _timed=fail, timings={}, root=None, limit=1, snapshot=None)
        exec(compile(ast.Module(body=[block], type_ignores=[]), proof.__file__, "exec"), env)
        self.assertIs(env["stable"], False)
