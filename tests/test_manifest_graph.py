import json
import sys
import unittest

from cloneparity.manifest_graph import typescript_graph, rust_graph
from cloneparity.inference import owners


class ManifestTests(unittest.TestCase):
    def test_typescript_workspace_and_jsonc(self):
        files = {
            "packages/core/package.json": b'{"name":"@app/core"}',
            "packages/core/tsconfig.json": b'{"compilerOptions":{}}',
            "packages/ui/package.json": b'{"name":"@app/ui","dependencies":{"@app/core":"workspace:*"}}',
            "packages/ui/tsconfig.json": b'{// comment\n"references":[{"path":"../core"},],}',
            "packages/other/package.json": b'{"name":"other"}',
        }
        graph = typescript_graph(files)
        direct, unknown, _ = owners(files, ["packages/core/src/a.ts"])
        self.assertEqual(unknown, [])
        self.assertEqual(graph.affected(direct), sorted(set(files) - {"packages/other/package.json"}))
        self.assertIn("packages/core/tsconfig.json", graph.edges["packages/ui/tsconfig.json"])

    def test_typescript_ambiguous_unresolved_and_strings(self):
        files = {
            "a/package.json": b'{"name":"a"}',
            "b/package.json": b'{"name":"a"}',
            "c/package.json": b'{"dependencies":{"a":"*","missing":"workspace:*"}}',
            "c/tsconfig.json": b'{"compilerOptions":{"paths":{"x":["https://x/*"]}},/*x*/"extends":"../missing",}',
        }
        graph = typescript_graph(files)
        self.assertTrue({"a/package.json", "b/package.json"} <= graph.edges["c/package.json"])
        self.assertGreaterEqual(graph.issue_count, 4)

    @unittest.skipIf(sys.version_info < (3, 11), "stdlib tomllib requires Python 3.11")
    def test_rust_workspace_inheritance_and_target(self):
        files = {
            "Cargo.toml": b'[workspace]\nmembers=["core","app","tool"]\n[workspace.dependencies]\ncore={path="core"}',
            "core/Cargo.toml": b'[package]\nname="core"',
            "app/Cargo.toml": b'[package]\nname="app"\n[dependencies]\ncore={workspace=true}',
            "tool/Cargo.toml": b'[package]\nname="tool"\n[target.\'cfg(unix)\'.build-dependencies]\napp={path="../app"}',
        }
        graph = rust_graph(files)
        self.assertIn("core/Cargo.toml", graph.edges["app/Cargo.toml"])
        self.assertIn("app/Cargo.toml", graph.edges["tool/Cargo.toml"])
        self.assertEqual(graph.affected(["core/Cargo.toml"]), ["app/Cargo.toml", "core/Cargo.toml", "tool/Cargo.toml"])

    @unittest.skipIf(sys.version_info < (3, 11), "stdlib tomllib requires Python 3.11")
    def test_rust_invalid_and_external(self):
        graph = rust_graph({"a/Cargo.toml": b'[dependencies]\nx={path="../../outside"}',
                            "b/Cargo.toml": b'bad ='})
        self.assertEqual(graph.edge_count, 0)
        self.assertEqual(graph.issue_count, 2)


if __name__ == "__main__":
    unittest.main()
