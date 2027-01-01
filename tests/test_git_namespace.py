import unittest

from cloneparity.gitutil import without_git_locals


class GitNamespaceTests(unittest.TestCase):
    def test_namespace_is_not_inherited(self):
        for keep_config in (False, True):
            with self.subTest(keep_config=keep_config):
                env = {"GIT_NAMESPACE": "source", "git_namespace": "other", "PATH": "bin"}
                self.assertEqual(without_git_locals(env, keep_config=keep_config), {"PATH": "bin"})
