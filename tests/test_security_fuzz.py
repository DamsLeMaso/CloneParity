"""Deterministic seeded fuzzing for path and Git framing boundaries."""
from __future__ import annotations

import random
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.engine import UsageError
from cloneparity.gitutil import GitError, changed_paths, gitlinks, untracked_paths
from cloneparity.manifest_graph import rust_graph, typescript_graph
from cloneparity.proof import _relative
from cloneparity.workspace import safe_rel

CHARS = "ab./\\:C NUL\x00\n\r\t\u202eé¹"


class PathBoundaryFuzzTests(unittest.TestCase):
    def test_safe_rel_random_inputs_never_escape(self):
        rng = random.Random(20261230)
        for _ in range(3000):
            value = "".join(rng.choice(CHARS) for _ in range(rng.randrange(0, 24)))
            try:
                result = safe_rel(value)
            except ValueError:
                continue
            self.assertFalse(result.startswith(("/", "\\")), repr(value))
            self.assertNotIn("\\", result, repr(value))
            self.assertNotIn("..", result.split("/"), repr(value))
            self.assertNotIn(":", result.split("/")[0], repr(value))

    def test_proof_relative_random_inputs_are_safe_or_rejected(self):
        rng = random.Random(20261231)
        for _ in range(3000):
            value = "".join(rng.choice(CHARS) for _ in range(rng.randrange(0, 24)))
            try:
                parts = _relative(value)
            except UsageError:
                continue
            self.assertEqual("/".join(parts), value)
            self.assertTrue(all(
                part and part not in {".", ".."} and part.lower() != ".git"
                and not part.endswith((" ", "."))
                and not any(c in part for c in '\\:*?"<>|')
                and not any(ord(c) < 32 or ord(c) == 127 or c == "\ufffd"
                            or 0xD800 <= ord(c) <= 0xDFFF for c in part)
                for part in parts), repr(value))


class GitFramingFuzzTests(unittest.TestCase):
    TOKENS = ("M", "D", "A", "\0", "a", "b", " ", "\t", "\n", "\r",
              "100644", "160000", "blob", "commit", "a" * 40, "b" * 64)

    def test_random_git_outputs_only_fail_with_git_error(self):
        rng = random.Random(20261232)
        for _ in range(2500):
            raw = "".join(rng.choice(self.TOKENS) for _ in range(rng.randrange(0, 14)))
            with patch("cloneparity.gitutil.git", return_value=raw):
                try:
                    paths = untracked_paths(Path("."), bool(rng.getrandbits(1)))
                except GitError:
                    pass
                else:
                    self.assertEqual(paths, sorted(paths))
                    self.assertTrue(all(isinstance(p, str) and p for p in paths))
                try:
                    changes = changed_paths(None)
                except GitError:
                    pass
                else:
                    for status, path in changes:
                        self.assertEqual(len(status), 1)
                        self.assertTrue(path)
                try:
                    links = gitlinks(Path("."))
                except GitError:
                    pass
                else:
                    self.assertTrue(all(isinstance(p, str) and p for p in links))


class ManifestParserFuzzTests(unittest.TestCase):
    TOKENS = ("{", "}", "[", "]", '"a"', '"path"', '"../x"', ":", "=", ",",
              "1", "true", "package", "workspace", "dependencies", "[package]",
              "[dependencies]", "x", '"0.1"', "/**/", "//x\n", "\n", "\x00",
              "\\", '".."', "references", "extends", "compilerOptions")

    def test_random_manifests_only_report_issues(self):
        rng = random.Random(20261233)
        parsers = [(typescript_graph, "package.json")]
        if sys.version_info >= (3, 11):
            parsers.append((rust_graph, "Cargo.toml"))
        for parser, filename in parsers:
            for _ in range(400):
                files = {}
                for index in range(rng.randrange(1, 4)):
                    raw = "".join(rng.choice(self.TOKENS)
                                  for _ in range(rng.randrange(0, 24))).encode("utf-8")
                    files[f"d{index}/{filename}"] = raw
                graph = parser(files)
                self.assertTrue(all(source in files for source in graph.edges))
                self.assertTrue(all(target in files for targets in graph.edges.values()
                                    for target in targets))


if __name__ == "__main__":
    unittest.main()
