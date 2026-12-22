import random
import unittest
from cloneparity.inference import python_graph, dotnet_graph, owners, describe, Graph


class InferenceTests(unittest.TestCase):
    def test_python_transitive_relative_and_package_init(self):
        files = {'src/pkg/__init__.py': b'', 'src/pkg/core.py': b'',
                 'src/pkg/api.py': b'from . import core',
                 'tests/test_api.py': b'from pkg.api import X', 'tests/test_other.py': b'import math'}
        g = python_graph(files, ['.', 'src'])
        self.assertIn('src/pkg/core.py', g.edges['src/pkg/api.py'])
        self.assertIn('src/pkg/__init__.py', g.edges['src/pkg/api.py'])
        self.assertEqual(g.affected(['src/pkg/core.py']), ['src/pkg/api.py', 'src/pkg/core.py', 'tests/test_api.py'])
        self.assertNotIn('tests/test_other.py', g.affected(['src/pkg/__init__.py']))

    def test_python_ambiguous_and_dynamic(self):
        g = python_graph({'x.py': b'', 'src/x.py': b'', 'use.py': b'import x\n__import__("x")',
                          'bad.py': b'if'}, ['.', 'src'])
        self.assertEqual(g.edges['use.py'], {'x.py', 'src/x.py'})
        self.assertGreaterEqual(g.issue_count, 3)

    def test_dotnet_reference_and_ownership(self):
        files = {'Core/Core.csproj': b'<Project/>', 'App/App.csproj': b'<Project><ItemGroup Condition="x"><ProjectReference Include="..\\Core\\Core.csproj"/></ItemGroup></Project>',
                 'Tests/Tests.csproj': b'<Project><ProjectReference Include="../App/App.csproj"/><ProjectReference Include="$(Unknown)"/></Project>'}
        g = dotnet_graph(files)
        direct, unknown, ambiguous = owners(g.edges, ['Core/File.cs', 'README.md'])
        self.assertEqual(direct, {'Core/Core.csproj'})
        self.assertEqual(unknown, ['README.md'])
        self.assertEqual(ambiguous, [])
        self.assertEqual(g.affected(direct), sorted(files))
        self.assertEqual(g.issue_count, 2)
        self.assertTrue(describe(g, direct, unknown)['full_validation_required'])

    def test_dotnet_external_and_dtd_refused(self):
        g = dotnet_graph({'a.csproj': b'<!DOCTYPE Project [<!ENTITY x "a">]><Project/>',
                          'b.csproj': b'<Project><ProjectReference Include="../outside.csproj"/></Project>'})
        self.assertEqual(g.issue_count, 2)
        self.assertEqual(sum(map(len, g.edges.values())), 0)

    def test_dotnet_glob_traversal_and_linked_code(self):
        files = {'Build.csproj': b'<Project><ProjectReference Include="Core*/*.csproj"/><ProjectReference Include="tests/**/*.csproj"/></Project>',
                 'Core/Core.csproj': b'<Project/>',
                 'Core.Strong/Core.Strong.csproj': b'<Project><Compile Include="../Core/**/*.cs"/></Project>',
                 'tests/T.csproj': b'<Project><ProjectReference Include="../Core/Core.csproj"/></Project>',
                 'tests/nested/T.csproj': b'<Project/>'}
        graph = dotnet_graph(files)
        self.assertEqual(graph.edges['Build.csproj'], set(files) - {'Build.csproj'})
        direct, unknown, ambiguous = owners(files, ['Core/a.cs'], graph.linked_inputs)
        self.assertIn('Core.Strong/Core.Strong.csproj', direct)
        self.assertIn('Core/Core.csproj', direct)
        self.assertEqual(ambiguous, ['Core/a.cs'])
        self.assertEqual(unknown, [])
        self.assertIn('tests/T.csproj', graph.affected(direct))

    def test_random_reverse_closure(self):
        rng = random.Random(20261217)
        for _ in range(1000):
            nodes = [str(n) for n in range(rng.randrange(1, 25))]
            g = Graph(nodes)
            for a in nodes:
                for b in nodes:
                    if rng.random() < .08:
                        g.link(a, b)
            seed = set(rng.sample(nodes, rng.randrange(len(nodes) + 1)))
            expected = set(seed)
            while True:
                more = {a for a in nodes if g.edges[a] & expected} | expected
                if more == expected:
                    break
                expected = more
            self.assertEqual(g.affected(seed), sorted(expected))


if __name__ == '__main__':
    unittest.main()
