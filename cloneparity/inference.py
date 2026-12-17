"""Bounded, advisory dependency discovery; never imports or builds project code."""
from __future__ import annotations

import ast
import fnmatch
import posixpath
import re
import xml.etree.ElementTree as ET
from collections import defaultdict, deque
from pathlib import PurePosixPath

MAX_FILES = 20000
MAX_BYTES = 64 * 1024 * 1024
MAX_FILE_BYTES = 1024 * 1024
MAX_ISSUES = 100
MAX_EDGES = 500000
MAX_GLOB_CHECKS = 2000000
MAX_LINKED_INPUTS = 20000


def _below(path, root):
    return root == '.' or path == root or path.startswith(root + '/')


def _module(path, root):
    if not _below(path, root):
        return None
    rel = path if root == '.' else path[len(root) + 1:]
    parts = rel[:-3].split('/')
    if parts[-1] == '__init__':
        parts.pop()
    return '.'.join(parts) if parts and all(p.isidentifier() for p in parts) else None


class Graph:
    def __init__(self, nodes):
        self.edges = {p: set() for p in sorted(nodes)}
        self.issues = []
        self.issue_count = 0
        self.edge_count = 0
        self.linked_inputs = defaultdict(set)

    def issue(self, path, reason):
        self.issue_count += 1
        if len(self.issues) < MAX_ISSUES:
            self.issues.append({'path': path, 'reason': reason})

    def link(self, source, target):
        if source != target and target not in self.edges[source]:
            if self.edge_count >= MAX_EDGES:
                raise ValueError("dependency edge budget exceeded")
            self.edges[source].add(target)
            self.edge_count += 1

    def affected(self, changed):
        reverse = defaultdict(set)
        for source, targets in self.edges.items():
            for target in targets:
                reverse[target].add(source)
        result = set(changed) & self.edges.keys()
        queue = deque(sorted(result))
        while queue:
            for dependent in reverse[queue.popleft()]:
                if dependent not in result:
                    result.add(dependent)
                    queue.append(dependent)
        return sorted(result)


# Stable facts deliberately retain no AST, source text, literals or executable code.
# The module names and import levels can be resolved again against a new graph.
DYNAMIC_IMPORTS = {"__import__", "import_module", "exec", "eval", "run_module", "run_path"}
FACT_WARNINGS = {"dynamic execution or import: " + name for name in DYNAMIC_IMPORTS} | {
    "sys.path manipulation or inspection requires review",
    "pytest plugin dependencies require review",
}


def python_facts(raw, path):
    try:
        tree = ast.parse(raw, filename=path)
    except (SyntaxError, ValueError, RecursionError):
        return None
    facts = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            facts.extend(["i", alias.name] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            facts.append(["f", node.level, node.module or "", [alias.name for alias in node.names]])
        elif isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ""
            if name in DYNAMIC_IMPORTS:
                facts.append(["w", "dynamic execution or import: " + name])
        elif isinstance(node, ast.Attribute) and node.attr == "path" and isinstance(node.value, ast.Name) and node.value.id == "sys":
            facts.append(["w", "sys.path manipulation or inspection requires review"])
        elif isinstance(node, ast.Name) and node.id == "pytest_plugins":
            facts.append(["w", "pytest plugin dependencies require review"])
    return facts


def python_graph(files, roots, fact_provider=None):
    """Resolve imports against the CURRENT module index, optionally reusing syntax facts."""
    graph = Graph(files)
    modules = defaultdict(set)
    names = defaultdict(set)
    for path in sorted(files):
        for root in roots:
            name = _module(path, root)
            if name:
                modules[name].add(path)
                names[path].add(name)
        if not names[path]:
            graph.issue(path, 'no module name under configured roots')
    for name, paths in sorted(modules.items()):
        if len(paths) > 1:
            graph.issue(sorted(paths)[0], 'ambiguous module: ' + name)
    def resolve(path, name):
        parts = name.split('.')
        for n in range(1, len(parts) + 1):
            for target in modules.get('.'.join(parts[:n]), ()):
                graph.link(path, target)
    provider = fact_provider or (lambda path, raw: python_facts(raw, path))
    for path, raw in sorted(files.items()):
        facts = provider(path, raw)
        if facts is None:
            graph.issue(path, 'Python syntax unavailable')
            continue
        for name in sorted(names[path]):
            resolve(path, name)
        for fact in facts:
            if fact[0] == "i":
                resolve(path, fact[1])
            elif fact[0] == "f":
                _, level, module, aliases = fact
                bases = set()
                if level:
                    for name in sorted(names[path]):
                        package = name.split('.') if path.endswith('/__init__.py') else name.split('.')[:-1]
                        if len(package) < level:
                            graph.issue(path, 'relative import outside known package')
                            continue
                        prefix = package[:len(package) - level + 1]
                        bases.add('.'.join(prefix + ([module] if module else [])))
                elif module:
                    bases.add(module)
                for base in sorted(bases):
                    resolve(path, base)
                    for alias in aliases:
                        if alias == '*':
                            graph.issue(path, 'star import requires review')
                        else:
                            resolve(path, base + '.' + alias)
            else:
                graph.issue(path, fact[1])
    return graph


def _msbuild_path(project, include):
    if (not include or len(include) > 1024 or any(c in include for c in '$@%:;[]')
            or include.startswith(('/', '\\'))):
        return None
    parts = include.replace('\\', '/').split('/')
    wildcard = False
    for part in parts:
        if part == '..' and wildcard:
            return None
        wildcard |= '*' in part or '?' in part
    target = posixpath.normpath(posixpath.join(posixpath.dirname(project), '/'.join(parts)))
    return None if target == '..' or target.startswith('../') else target


def _glob_match(path, pattern):
    """Segment-wise union for simple MSBuild globs; ** includes zero directories."""
    parts = path.casefold().split('/')
    states = {0}
    for token in pattern.casefold().split('/'):
        if not states:
            return False
        if token == '**':
            states = set(range(min(states), len(parts) + 1))
        else:
            states = {i + 1 for i in states if i < len(parts) and fnmatch.fnmatchcase(parts[i], token)}
    return len(parts) in states


def dotnet_graph(files):
    """Extract static ProjectReference edges and external file ownership hints."""
    graph = Graph(files)
    folded = defaultdict(list)
    for path in files:
        folded[path.casefold()].append(path)
    checks = linked = 0
    for path, raw in sorted(files.items()):
        # ElementTree does not need DTDs or entities for project manifests.
        if b'\x00' in raw or re.search(br'<!\s*(?:DOCTYPE|ENTITY)', raw, re.I):
            graph.issue(path, 'unsupported XML encoding or DTD')
            continue
        try:
            tree = ET.fromstring(raw)
        except (ET.ParseError, ValueError, RecursionError):
            graph.issue(path, 'invalid project XML')
            continue
        if tree.tag.split('}')[-1] != 'Project':
            graph.issue(path, 'not an MSBuild Project')
            continue
        for node in tree.iter():
            tag = node.tag.split('}')[-1]
            if 'Condition' in node.attrib:
                graph.issue(path, 'conditional MSBuild evaluation not performed')
            if tag in {'Import', 'ImportGroup', 'Choose', 'Target', 'UsingTask'}:
                graph.issue(path, 'MSBuild evaluation required: ' + tag)
            if tag == 'ProjectReference':
                target = _msbuild_path(path, node.get('Include'))
                if target is None:
                    graph.issue(path, 'nonliteral or external ProjectReference')
                    continue
                if '*' in target or '?' in target:
                    checks += len(files)
                    if checks > MAX_GLOB_CHECKS:
                        raise ValueError('project-reference glob budget exceeded')
                    matches = [p for p in files if _glob_match(p, target)]
                    graph.issue(path, 'static ProjectReference glob; evaluation not performed')
                else:
                    matches = folded.get(target.casefold(), [])
                    if matches and matches != [target]:
                        graph.issue(path, 'case-ambiguous ProjectReference')
                if not matches:
                    graph.issue(path, 'unresolved ProjectReference')
                for match in matches:
                    graph.link(path, match)
            elif tag in {'Compile', 'Content', 'None', 'EmbeddedResource', 'AdditionalFiles', 'Analyzer'}:
                include = node.get('Include')
                if not include:
                    continue
                target = _msbuild_path(path, include)
                if target is None:
                    graph.issue(path, 'nonliteral or external ' + tag + ' input')
                    continue
                # Explicit includes outside a project directory can make a
                # different project own the same source file (e.g. StrongName).
                # For globs use the literal directory prefix conservatively.
                parts = target.split('/')
                first_glob = next((i for i, p in enumerate(parts) if '*' in p or '?' in p), None)
                hint = (('/'.join(parts[:first_glob]) or '.', True) if first_glob is not None
                        else (target, False))
                if not _below(hint[0], str(PurePosixPath(path).parent)):
                    if hint not in graph.linked_inputs[path]:
                        linked += 1
                        if linked > MAX_LINKED_INPUTS:
                            raise ValueError('linked input budget exceeded')
                        graph.linked_inputs[path].add(hint)
                    graph.issue(path, 'cross-directory ' + tag + ' input; conservative ownership')
    return graph


def owners(projects, changed, linked_inputs=None):
    result, unknown, ambiguous = set(), [], []
    by_directory, by_file = defaultdict(set), defaultdict(set)
    for project in projects:
        by_directory[str(PurePosixPath(project).parent).casefold()].add(project)
    for project, hints in (linked_inputs or {}).items():
        for path, directory in hints:
            (by_directory if directory else by_file)[path.casefold()].add(project)
    for path in sorted(changed):
        matches = set(by_file[path.casefold()])
        for parent in PurePosixPath(path).parents:
            matches.update(by_directory[str(parent).casefold()])
        if not matches:
            unknown.append(path)
        else:
            result.update(matches)
            if len(matches) > 1:
                ambiguous.append(path)
    return result, unknown, ambiguous


def describe(graph, direct, unknown, ambiguous=(), include_graph=False):
    affected = graph.affected(direct)
    data = {'nodes': len(graph.edges), 'edges': sum(map(len, graph.edges.values())),
            'direct': sorted(direct), 'affected': affected, 'unknown_paths': sorted(unknown),
            'ambiguous_owners': sorted(ambiguous), 'issue_count': graph.issue_count,
            'issues': graph.issues, 'acceptance': 'not_executed', 'full_validation_required': True}
    if include_graph:
        data['dependencies'] = {k: sorted(v) for k, v in graph.edges.items()}
    return data
