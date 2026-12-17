"""Static workspace manifest adapters. No npm, tsc, cargo or project execution."""
from __future__ import annotations

import json
import posixpath
import re
from collections import defaultdict
from pathlib import PurePosixPath

from .inference import Graph

TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|//[^\r\n]*|/\*[\s\S]*?\*/')
TRAILING = re.compile(r'"(?:\\.|[^"\\])*"|,(?=\s*[}\]])')
DEPENDENCIES = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate manifest key")
        result[key] = value
    return result


def _json(raw, jsonc=False):
    text = raw.decode("utf-8-sig")
    if jsonc:
        text = TOKEN.sub(lambda m: m[0] if m[0].startswith('"') else " ", text)
        text = TRAILING.sub(lambda m: m[0] if m[0].startswith('"') else "", text)
    data = json.loads(text, object_pairs_hook=_pairs)
    if not isinstance(data, dict):
        raise ValueError("manifest must be an object")
    return data


def _relative(source, value):
    if (not isinstance(value, str) or not value or len(value) > 1024
            or any(c in value for c in ":*?[]$%") or value.startswith(("/", "\\"))):
        return None
    target = posixpath.normpath(posixpath.join(posixpath.dirname(source), value.replace("\\", "/")))
    return None if target == ".." or target.startswith("../") else target


def _at(graph, source, value, default, kind):
    target = _relative(source, value)
    if target is not None:
        candidates = [target, posixpath.join(target, default)]
        if default == "tsconfig.json" and not target.endswith(".json"):
            candidates.append(target + ".json")
        found = [p for p in candidates if p in graph.edges]
        if found:
            for p in found:
                graph.link(source, p)
            return
    graph.issue(source, "unresolved or external " + kind)


def is_typescript_manifest(path):
    name = PurePosixPath(path).name
    return name == "package.json" or (name.startswith("tsconfig") and name.endswith(".json"))


def typescript_graph(files):
    graph = Graph(files)
    parsed, packages, directories = {}, defaultdict(set), defaultdict(list)
    for path, raw in sorted(files.items()):
        is_package = PurePosixPath(path).name == "package.json"
        try:
            data = _json(raw, not is_package)
        except (ValueError, UnicodeError, RecursionError):
            graph.issue(path, "invalid JSON/JSONC manifest")
            continue
        parsed[path] = data
        directories[str(PurePosixPath(path).parent)].append(path)
        if is_package and isinstance(data.get("name"), str):
            packages[data["name"]].add(path)
    for name, paths in sorted(packages.items()):
        if len(paths) > 1:
            graph.issue(sorted(paths)[0], "ambiguous package name: " + name)
    for path, data in parsed.items():
        if PurePosixPath(path).name == "package.json":
            for section in DEPENDENCIES:
                deps = data.get(section, {})
                if not isinstance(deps, dict):
                    graph.issue(path, "invalid dependency table: " + section)
                    continue
                for name, spec in deps.items():
                    if not isinstance(spec, str):
                        graph.issue(path, "invalid package dependency")
                        continue
                    targets = packages.get(name, ())
                    for target in targets:
                        graph.link(path, target)
                    if spec.startswith(("file:", "link:", "portal:")):
                        _at(graph, path, spec.split(":", 1)[1], "package.json", "local package")
                    elif spec.startswith("workspace:"):
                        alias = spec[len("workspace:"):]
                        if alias.startswith(("./", "../")):
                            _at(graph, path, alias, "package.json", "workspace package")
                        elif not targets:
                            graph.issue(path, "unresolved workspace dependency")
                    elif spec.startswith("npm:"):
                        # npm aliases may refer to a different local package name.
                        alias = spec[4:].rsplit("@", 1)[0] if "@" in spec[5:] else spec[4:]
                        for target in packages.get(alias, ()):
                            graph.link(path, target)
            if "workspaces" in data:
                graph.issue(path, "workspace membership not evaluated")
            if "exports" in data or "imports" in data:
                graph.issue(path, "package module resolution not evaluated")
        else:
            refs = data.get("references", [])
            if not isinstance(refs, list):
                graph.issue(path, "invalid TypeScript references")
            else:
                for ref in refs:
                    _at(graph, path, ref.get("path") if isinstance(ref, dict) else None,
                        "tsconfig.json", "TypeScript reference")
            ext = data.get("extends", [])
            ext = [ext] if isinstance(ext, str) else ext
            if not isinstance(ext, list):
                graph.issue(path, "invalid TypeScript extends")
            else:
                for value in ext:
                    _at(graph, path, value, "tsconfig.json", "TypeScript extends")
            options = data.get("compilerOptions", {})
            if not isinstance(options, dict):
                graph.issue(path, "invalid TypeScript compilerOptions")
                options = {}
            if any(k in data for k in ("files", "include", "exclude")) or "paths" in options:
                graph.issue(path, "TypeScript source ownership/module aliases not evaluated")
    # Package and config in one directory are related; use a star instead of a clique.
    for members in directories.values():
        pivot = sorted(members)[0]
        for path in members:
            graph.link(pivot, path)
            graph.link(path, pivot)
    return graph


def rust_graph(files):
    try:
        import tomllib
    except ImportError as exc:
        raise ValueError("Rust manifest inference requires Python 3.11+ (stdlib tomllib)") from exc
    graph = Graph(files)
    parsed, workspaces = {}, {}
    for path, raw in sorted(files.items()):
        try:
            data = tomllib.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeError, RecursionError):
            graph.issue(path, "invalid Cargo TOML")
            continue
        parsed[path] = data
        ws = data.get("workspace")
        if isinstance(ws, dict):
            workspaces[path] = ws
            graph.issue(path, "Cargo workspace membership and feature resolution not evaluated")
    def tables(data):
        for name in ("dependencies", "dev-dependencies", "build-dependencies"):
            value = data.get(name, {})
            if isinstance(value, dict):
                yield value
        target = data.get("target", {})
        if isinstance(target, dict):
            for value in target.values():
                if isinstance(value, dict):
                    for name in ("dependencies", "dev-dependencies", "build-dependencies"):
                        deps = value.get(name, {})
                        if isinstance(deps, dict):
                            yield deps
    for path, data in parsed.items():
        # Include all ancestor workspaces conservatively; an explicit workspace
        # can instead point to a sibling and is handled as another candidate.
        ancestors = [str(p / "Cargo.toml") for p in PurePosixPath(path).parents]
        package = data.get("package", {})
        if isinstance(package, dict) and isinstance(package.get("workspace"), str):
            target = _relative(path, package["workspace"])
            if target is not None:
                ancestors.append(posixpath.join(target, "Cargo.toml"))
            else:
                graph.issue(path, "external Cargo workspace")
        ws_paths = sorted(set(ancestors) & workspaces.keys())
        for ws_path in ws_paths:
            graph.link(path, ws_path)
        for deps in tables(data):
            for name, spec in deps.items():
                if not isinstance(spec, dict):
                    continue
                if "path" in spec:
                    _at(graph, path, spec["path"], "Cargo.toml", "Cargo path dependency")
                if spec.get("workspace") is True:
                    found = False
                    for ws_path in ws_paths:
                        ws_deps = workspaces[ws_path].get("dependencies", {})
                        if isinstance(ws_deps, dict) and name in ws_deps:
                            found = True
                            inherited = ws_deps[name]
                            if isinstance(inherited, dict) and "path" in inherited:
                                # Resolve relative to the workspace root, not the member.
                                target = _relative(ws_path, inherited["path"])
                                if target is not None and posixpath.join(target, "Cargo.toml") in files:
                                    graph.link(path, posixpath.join(target, "Cargo.toml"))
                                else:
                                    graph.issue(path, "unresolved inherited Cargo path dependency")
                    if not found:
                        graph.issue(path, "unresolved inherited Cargo dependency")
        if "patch" in data or "replace" in data:
            graph.issue(path, "Cargo patch/replace resolution not evaluated")
    return graph
