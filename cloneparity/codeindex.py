"""Repository code index: safe discovery, parsing cache, symbols and graphs.

Builds a deterministic, read-only index of a Git working tree (tracked and
non-ignored untracked files). Source files are never imported or executed.
Symlinks, junctions/reparse points, oversized or binary files are skipped and
reported in ``skipped`` instead of being followed.
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import posixpath
import stat
import threading
from pathlib import Path
from typing import Iterable

from .codeparse import (ParsedFile, language_for, parse_text, _CALL_KEYWORDS)
from .engine import UsageError
from .gitutil import GitError, git, repo_root
from .workspace import safe_rel

MAX_FILES = 100000
MAX_BYTES = 128 * 1024 * 1024
MAX_FILE_BYTES = 1024 * 1024
MAX_INDEX_CACHE = 8
MAX_PARSE_CACHE = 100000

DEFAULT_EXCLUDES = (
    ".git", "node_modules", "vendor", "dist", "build", "target", "__pycache__",
    ".venv", "venv", ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    ".next", ".nuxt", "coverage", ".idea", ".vscode", ".gradle", "bin", "obj",
    "*.min.js", "*.min.css", "*.map", "*.lock", "package-lock.json", "uv.lock",
    "Cargo.lock", "*.png", "*.jpg", "*.jpeg", "*.gif", "*.svg", "*.pdf",
    "*.zip", "*.gz", "*.so", "*.dll", "*.dylib", "*.pyc", "*.class", "*.jar",
    "*.wasm", "*.ico", "*.woff", "*.woff2", "*.ttf", "*.mp4", "*.mov",
)

TEXT_EXTENSIONS = {
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".sh", ".bash", ".zsh",
    ".sql", ".html", ".htm", ".css", ".scss", ".sass", ".less", ".xml", ".txt",
    ".rst", ".proto", ".graphql", ".gql", ".vue", ".svelte", ".ex", ".exs",
    ".kt", ".kts", ".swift", ".php", ".pl", ".lua", ".r", ".dart", ".scala",
}

_PARSE_CACHE: dict[tuple[str, str], ParsedFile] = {}
_INDEX_CACHE: dict[tuple, tuple[tuple, "CodeIndex"]] = {}
_CACHE_LOCK = threading.Lock()


def _is_excluded(path: str, extra: Iterable[str] = ()) -> bool:
    parts = path.split("/")
    patterns = DEFAULT_EXCLUDES + tuple(extra)
    for pattern in patterns:
        pattern = pattern.rstrip("/")
        if fnmatch.fnmatchcase(path, pattern):
            return True
        for part in parts:
            if fnmatch.fnmatchcase(part, pattern):
                return True
    return False


def _read_regular(root: Path, rel: str, limit: int) -> tuple[bytes | None, str | None]:
    """Read one regular file without following links; return (bytes, skip_reason)."""
    try:
        clean = safe_rel(rel)
    except ValueError:
        return None, "unsafe path"
    parts = clean.split("/")
    # Refuse any symlink or reparse point in the path, not only the leaf.
    current = root
    for part in parts[:-1]:
        current = current / part
        try:
            parent = current.lstat()
        except OSError:
            return None, "missing"
        if stat.S_ISLNK(parent.st_mode) or getattr(parent, "st_file_attributes", 0) & 0x400:
            return None, "link or reparse point"
    target = root.joinpath(*parts)
    try:
        before = target.lstat()
    except OSError:
        return None, "missing"
    if stat.S_ISLNK(before.st_mode) or getattr(before, "st_file_attributes", 0) & 0x400:
        return None, "link or reparse point"
    if not stat.S_ISREG(before.st_mode):
        return None, "not a regular file"
    if before.st_size > limit:
        return None, "file too large"
    try:
        resolved = target.resolve(strict=True)
        if not resolved.is_relative_to(root):
            return None, "outside repository"
    except OSError:
        return None, "unresolvable path"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(target, flags)
    except OSError:
        return None, "unreadable"
    try:
        opened = os.fstat(fd)
        if ((opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                or not stat.S_ISREG(opened.st_mode) or opened.st_size != before.st_size):
            return None, "changed during read"
        chunks, remaining = [], limit + 1
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        after = os.fstat(fd)
    finally:
        os.close(fd)
    stamp = lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_mode)
    raw = b"".join(chunks)
    if len(raw) > limit or len(raw) != before.st_size or stamp(before) != stamp(after):
        return None, "changed during read"
    return raw, None


def _looks_binary(raw: bytes) -> bool:
    head = raw[:8192]
    return b"\x00" in head


def _language(path: str) -> str | None:
    lang = language_for(path)
    if lang:
        return lang
    lower = path.lower()
    dot = lower.rfind(".")
    if dot >= 0 and lower[dot:] in TEXT_EXTENSIONS:
        return "text"
    return None


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _parse_cached(path: str, language: str, raw: bytes, sha: str) -> ParsedFile:
    key = (path, language + ":" + sha)
    with _CACHE_LOCK:
        cached = _PARSE_CACHE.get(key)
    if cached is not None:
        return cached
    text = raw.decode("utf-8", "replace")
    if language == "text":
        parsed = ParsedFile(path=path, language="text")
    else:
        parsed = parse_text(path, language, text)
    with _CACHE_LOCK:
        if len(_PARSE_CACHE) >= MAX_PARSE_CACHE:
            _PARSE_CACHE.clear()
        _PARSE_CACHE[key] = parsed
    return parsed


class CodeIndex:
    """Immutable snapshot of symbols, imports and dependency edges."""

    def __init__(self, root: Path, files: dict[str, dict], edges: dict[str, dict[str, float]],
                 edge_kinds: dict[str, dict[str, set[str]]], skipped: dict[str, str], stats: dict):
        self.root = root
        self.files = files            # path -> {language, size, sha, symbols, imports, refs}
        self.texts: dict[str, str] = {}
        self.edges = edges            # path -> {target: weight}
        self.edge_kinds = edge_kinds  # path -> {target: {kind, ...}}
        self.skipped = skipped
        self.stats = stats
        reverse: dict[str, set[str]] = {}
        for source, targets in self.edges.items():
            for target in targets:
                reverse.setdefault(target, set()).add(source)
        self.reverse_edges = reverse
        self.symbols: list[dict] = []
        self.by_name: dict[str, list[dict]] = {}
        self.by_lower: dict[str, list[dict]] = {}
        self.by_qual: dict[str, list[dict]] = {}
        self.by_qual_lower: dict[str, list[dict]] = {}
        self.by_path: dict[str, list[dict]] = {}
        self.by_id: dict[str, dict] = {}
        self._retriever = None
        for path in sorted(files):
            record = files[path]
            for symbol in record["symbols"]:
                item = dict(symbol)
                item["path"] = path
                item["language"] = record["language"]
                item["id"] = f"{path}:{symbol['line']}:{symbol['qualname']}"
                self.symbols.append(item)
                self.by_name.setdefault(symbol["name"], []).append(item)
                self.by_lower.setdefault(symbol["name"].lower(), []).append(item)
                self.by_qual.setdefault(symbol["qualname"], []).append(item)
                self.by_qual_lower.setdefault(symbol["qualname"].lower(), []).append(item)
                self.by_path.setdefault(path, []).append(item)
                self.by_id[item["id"]] = item

    # -- symbol queries -----------------------------------------------------
    def find_symbols(self, name: str, exact: bool = True, language: str | None = None,
                     kind: str | None = None, path_prefix: str | None = None,
                     limit: int = 100) -> list[dict]:
        if exact:
            seen_ids: set[str] = set()
            candidates = []
            for bucket in (self.by_name.get(name, []), self.by_qual.get(name, [])):
                for symbol in bucket:
                    if symbol["id"] not in seen_ids:
                        seen_ids.add(symbol["id"])
                        candidates.append(symbol)
            if not candidates:
                for bucket in (self.by_lower.get(name.lower(), []),
                               self.by_qual_lower.get(name.lower(), [])):
                    for symbol in bucket:
                        if symbol["id"] not in seen_ids:
                            seen_ids.add(symbol["id"])
                            candidates.append(symbol)
        else:
            needle = name.lower()
            seen_ids: set[str] = set()
            candidates = []
            # Scan the unique lower-case keys rather than every symbol; the
            # keys already group equal names, and sorting restores the
            # path/line order callers previously observed.
            for lower, syms in self.by_lower.items():
                if needle in lower:
                    for symbol in syms:
                        if symbol["id"] not in seen_ids:
                            seen_ids.add(symbol["id"])
                            candidates.append(symbol)
            for lower, syms in self.by_qual_lower.items():
                if needle in lower:
                    for symbol in syms:
                        if symbol["id"] not in seen_ids:
                            seen_ids.add(symbol["id"])
                            candidates.append(symbol)
            candidates.sort(key=lambda s: (s["path"], s["line"], s["qualname"]))
        if exact:
            needle = name.lower()
            declaration_kinds = {"function", "class", "struct", "interface", "trait",
                                 "enum", "type", "namespace", "module", "const", "variable"}
            # Ambiguous short names are common (`url_for` as a public function
            # and as a class method). Prefer the exact short name, top-level
            # declarations, then definitions over methods/headings.
            candidates.sort(key=lambda s: (
                0 if s["name"].lower() == needle else 1,
                0 if "." not in s["qualname"] else 1,
                0 if s["kind"] in declaration_kinds else (1 if s["kind"] == "method" else 2),
                s["path"], s["line"], s["qualname"]))
        out = []
        for symbol in candidates:
            if language and symbol["language"] != language:
                continue
            if kind and symbol["kind"] != kind:
                continue
            if path_prefix and not symbol["path"].startswith(path_prefix):
                continue
            out.append(symbol)
            if len(out) >= limit:
                break
        return out

    def file_symbols(self, path: str) -> list[dict]:
        return list(self.by_path.get(path, []))

    def dependencies(self, path: str, depth: int = 1) -> list[str]:
        return self._walk(path, self.edges, depth)

    def dependents(self, path: str, depth: int = 1) -> list[str]:
        return self._walk(path, self.reverse_edges, depth)

    @staticmethod
    def _walk(path: str, graph: dict[str, dict[str, float]] | dict[str, set[str]], depth: int) -> list[str]:
        seen = {path}
        frontier = {path}
        for _ in range(max(1, depth)):
            nxt: set[str] = set()
            for node in frontier:
                for target in graph.get(node, ()):
                    if target not in seen:
                        seen.add(target)
                        nxt.add(target)
            if not nxt:
                break
            frontier = nxt
        return sorted(seen - {path})

    def edge_weight(self, source: str, target: str) -> float:
        return self.edges.get(source, {}).get(target, 0.0)

    def summary(self) -> dict:
        return dict(self.stats)

    def text(self, path: str) -> str:
        return self.texts.get(path, "")


def _resolve_python(files: dict[str, dict]) -> dict[str, set[str]]:
    modules: dict[str, str] = {}
    for path in files:
        if not path.endswith(".py"):
            continue
        base = path[:-3].replace("/", ".")
        if base.endswith(".__init__"):
            base = base[:-9]
        modules.setdefault(base, path)
        if base.startswith("src."):
            modules.setdefault(base[4:], path)
    result: dict[str, set[str]] = {path: set() for path in files}

    def resolve(importer: str, base: str) -> None:
        parts = base.split(".")
        while parts:
            name = ".".join(parts)
            target = modules.get(name)
            if target and target != importer:
                result[importer].add(target)
                return
            parts.pop()

    for path, record in files.items():
        if not path.endswith(".py"):
            continue
        module = path[:-3].replace("/", ".")
        if module.endswith(".__init__"):
            module = module[:-9]
        package_parts = module.split(".") if path.endswith("/__init__.py") or path == "__init__.py" else module.split(".")[:-1]
        for imp in record["imports"]:
            if "level" not in imp:
                continue
            level = int(imp.get("level") or 0)
            mod = imp.get("module") or ""
            names = imp.get("names") or []
            bases: list[str] = []
            if level:
                if level - 1 > len(package_parts):
                    continue
                prefix = package_parts[:len(package_parts) - (level - 1)]
                bases.append(".".join(prefix + ([p for p in mod.split(".") if p] if mod else [])))
            elif mod:
                bases.append(mod)
            for base in bases:
                resolve(path, base)
                for alias in names:
                    if alias and alias != "*":
                        resolve(path, f"{base}.{alias}")
    return result


_JS_EXTS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".json")
_JS_SOURCE_EXTS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")


def _resolve_js(files: dict[str, dict]) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {path: set() for path in files}
    for path, record in files.items():
        if record["language"] not in ("javascript", "typescript"):
            continue
        folder = posixpath.dirname(path)
        for imp in record["imports"]:
            spec = imp.get("module") or ""
            if not spec.startswith("."):
                continue
            base = posixpath.normpath(posixpath.join(folder, spec))
            if base.startswith("../") or base == ".." or base.startswith("/"):
                continue
            candidates = [base, *[base + ext for ext in _JS_EXTS]]
            # TypeScript ESM emits `.js` specifiers for `.ts`/`.tsx` sources.
            dot = base.rfind(".")
            if dot > base.rfind("/"):
                stem, ext = base[:dot], base[dot:]
                if ext in (".js", ".jsx", ".mjs", ".cjs"):
                    candidates.extend(stem + source_ext for source_ext in _JS_SOURCE_EXTS)
            candidates.extend(posixpath.join(base, "index" + ext) for ext in _JS_EXTS)
            for candidate in candidates:
                if candidate in files and candidate != path:
                    result[path].add(candidate)
                    break
    return result


def _resolve_rust(files: dict[str, dict]) -> dict[str, set[str]]:
    modules: dict[str, str] = {}
    for path in files:
        if not path.endswith(".rs"):
            continue
        rel = path[4:] if path.startswith("src/") else path
        stem = rel[:-3]
        if stem.endswith("/mod"):
            stem = stem[:-4]
        if stem in ("lib", "main"):
            modules["crate"] = path
            continue
        modules["crate::" + stem.replace("/", "::")] = path
    result: dict[str, set[str]] = {path: set() for path in files}
    for path, record in files.items():
        if record["language"] != "rust":
            continue
        rel = path[4:] if path.startswith("src/") else path
        stem = rel[:-3]
        if stem.endswith("/mod"):
            stem = stem[:-4]
        if stem in ("lib", "main"):
            importer_module = "crate"
        else:
            importer_module = "crate::" + stem.replace("/", "::")
        folder = posixpath.dirname(path)
        for imp in record["imports"]:
            module = imp.get("module") or ""
            if not module:
                continue
            if "::" not in module and imp.get("kind") == "mod":
                # `mod foo;` resolves next to the declaring module file:
                # src/lib.rs -> src/foo.rs, src/foo.rs -> src/foo/bar.rs,
                # src/foo/mod.rs -> src/foo/bar.rs.
                rel_stem = rel[:-3]
                if rel_stem.endswith("/mod"):
                    base_dir = posixpath.dirname(rel_stem)
                elif rel_stem in ("lib", "main"):
                    base_dir = ""
                else:
                    base_dir = rel_stem
                candidates = [posixpath.join(base_dir, module + ".rs"),
                              posixpath.join(base_dir, module, "mod.rs")]
                for candidate in candidates:
                    if candidate in files and candidate != path:
                        result[path].add(candidate)
                continue
            if module.startswith("crate::"):
                full = module
            elif module.startswith("super::"):
                parts = importer_module.split("::")
                rest = module
                while rest.startswith("super::"):
                    if len(parts) > 1:
                        parts = parts[:-1]
                    rest = rest[len("super::"):]
                suffix = [part for part in rest.split("::") if part]
                full = "::".join(parts + suffix)
            elif module.startswith("self::"):
                full = importer_module + "::" + module[len("self::"):]
            else:
                full = "crate::" + module
            parts = full.split("::")
            while parts:
                target = modules.get("::".join(parts))
                if target and target != path:
                    result[path].add(target)
                    break
                parts.pop()
    return result


def _resolve_go(files: dict[str, dict]) -> dict[str, set[str]]:
    dirs: dict[str, list[str]] = {}
    for path, record in files.items():
        if record["language"] == "go":
            dirs.setdefault(posixpath.dirname(path), []).append(path)
    suffixes: dict[str, list[str]] = {}
    for folder in dirs:
        if not folder:
            continue
        parts = folder.split("/")
        for start in range(len(parts)):
            suffixes.setdefault("/".join(parts[start:]), []).append(folder)
    result: dict[str, set[str]] = {path: set() for path in files}
    for path, record in files.items():
        if record["language"] != "go":
            continue
        for imp in record["imports"]:
            module = imp.get("module") or ""
            if module in dirs:
                matches = [module]
            else:
                matches = []
                parts = module.split("/")
                for start in range(len(parts)):
                    suffix = "/".join(parts[start:])
                    if suffix in suffixes:
                        matches = suffixes[suffix]
                        break
            for folder in matches:
                for target in dirs[folder]:
                    if target != path:
                        result[path].add(target)
    return result


def _resolve_c(files: dict[str, dict]) -> dict[str, set[str]]:
    by_basename: dict[str, list[str]] = {}
    for path in files:
        by_basename.setdefault(posixpath.basename(path), []).append(path)
    result: dict[str, set[str]] = {path: set() for path in files}
    for path, record in files.items():
        if record["language"] not in ("c", "cpp"):
            continue
        folder = posixpath.dirname(path)
        for imp in record["imports"]:
            spec = (imp.get("module") or "").replace("\\", "/")
            if not spec:
                continue
            candidates = [posixpath.normpath(posixpath.join(folder, spec)), posixpath.normpath(spec)]
            matches = [c for c in candidates if c in files]
            if not matches:
                suffix = "/" + spec
                matches = [p for p in by_basename.get(posixpath.basename(spec), ())
                           if p.endswith(suffix)]
            for target in matches:
                if target != path:
                    result[path].add(target)
    return result


def _resolve_java(files: dict[str, dict]) -> dict[str, set[str]]:
    by_basename: dict[str, list[str]] = {}
    by_dir: dict[str, list[str]] = {}
    for path in files:
        lower = path.lower()
        if not lower.endswith((".java", ".cs")):
            continue
        by_basename.setdefault(posixpath.basename(path), []).append(path)
        parts = posixpath.dirname(path).split("/")
        for start in range(len(parts)):
            by_dir.setdefault("/".join(parts[start:]), []).append(path)
    result: dict[str, set[str]] = {path: set() for path in files}
    for path, record in files.items():
        language = record["language"]
        if language not in ("java", "csharp"):
            continue
        ext = ".java" if language == "java" else ".cs"
        for imp in record["imports"]:
            raw = (imp.get("module") or "").replace(".", "/").strip("/")
            if not raw:
                continue
            wildcard = raw.endswith("/*")
            module = raw[:-2] if wildcard else raw
            if wildcard:
                matches = by_dir.get(module, [])
            else:
                last = posixpath.basename(module)
                suffix = "/" + module + ext
                matches = [p for p in by_basename.get(last + ext, ())
                           if p == module + ext or p.endswith(suffix)]
                if not matches:
                    # Repositories whose source root is not at the package
                    # path still resolve a uniquely named type file.
                    fallback = by_basename.get(last + ext, ())
                    if len(fallback) == 1:
                        matches = list(fallback)
                if not matches and language == "csharp":
                    # `using Namespace;` has no type name: map it to files in
                    # the matching namespace directory.
                    matches = by_dir.get(module, [])
            for target in matches:
                if target != path and target.lower().endswith(ext):
                    result[path].add(target)
    return result


def _build_graph(files: dict[str, dict]) -> tuple[dict[str, dict[str, float]], dict[str, dict[str, set[str]]]]:
    imports: dict[str, set[str]] = {}
    for resolver in (_resolve_python, _resolve_js, _resolve_rust, _resolve_go, _resolve_c, _resolve_java):
        for source, targets in resolver(files).items():
            imports.setdefault(source, set()).update(targets)
    # Symbol call edges across files, restricted to the same language so
    # common names (load, add, run) do not link unrelated ecosystems.
    definitions: dict[tuple[str, str], set[str]] = {}
    for path, record in files.items():
        for symbol in record["symbols"]:
            definitions.setdefault((record["language"], symbol["name"]), set()).add(path)
    call_edges: dict[str, dict[str, float]] = {}
    for path, record in files.items():
        language = record["language"]
        for caller, callee in record["refs"]:
            if not callee or callee in _CALL_KEYWORDS:
                continue
            targets = definitions.get((language, callee), ())
            # Ambiguous names defined in many files (common constants, init
            # helpers) would create a dense clique of meaningless call edges.
            if len(targets) > 8:
                continue
            for target in targets:
                if target != path:
                    call_edges.setdefault(path, {})[target] = call_edges.get(path, {}).get(target, 0.0) + 1.0
    edges: dict[str, dict[str, float]] = {}
    kinds: dict[str, dict[str, set[str]]] = {}
    all_paths = set(files)
    for path in files:
        edges[path] = {}
        kinds[path] = {}
        for target in imports.get(path, ()):
            if target in all_paths and target != path:
                edges[path][target] = max(edges[path].get(target, 0.0), 1.0)
                kinds[path].setdefault(target, set()).add("import")
        for target, count in call_edges.get(path, {}).items():
            if target in all_paths and target != path:
                edges[path][target] = edges[path].get(target, 0.0) + min(0.75, 0.15 * count)
                kinds[path].setdefault(target, set()).add("call")
    return edges, kinds


def _list_paths(root: Path, includes: Iterable[str] = (), excludes: Iterable[str] = ()) -> list[str]:
    try:
        raw = git(["ls-files", "-z", "--cached", "--others", "--exclude-standard"], root)
    except GitError:
        raise UsageError("code map requires a local Git repository") from None
    paths = sorted({p for p in raw.split("\0") if p})
    include_list = [p for p in includes if p]
    extra = list(excludes)
    result = []
    for path in paths:
        if _is_excluded(path, extra):
            continue
        if include_list and not any(fnmatch.fnmatchcase(path, pattern) or path.startswith(pattern.rstrip("/") + "/")
                                    for pattern in include_list):
            continue
        result.append(path)
    return result


def _stat_signature(root: Path, paths: list[str]) -> tuple:
    rows = []
    for path in paths:
        try:
            st = (root / path).lstat()
            rows.append((path, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino, st.st_mode))
        except OSError:
            rows.append((path, None))
    return tuple(rows)


def build_index(repo: str | os.PathLike, *, includes: Iterable[str] = (), excludes: Iterable[str] = (),
                max_files: int = MAX_FILES, max_bytes: int = MAX_BYTES,
                max_file_bytes: int = MAX_FILE_BYTES, cache: bool = True) -> CodeIndex:
    includes = tuple(includes)
    excludes = tuple(excludes)
    root = repo_root(repo)
    paths = _list_paths(root, includes, excludes)
    if len(paths) > max_files:
        raise UsageError("code index file budget exceeded")
    options_key = (includes, excludes, max_files, max_bytes, max_file_bytes)
    if cache:
        signature = _stat_signature(root, paths)
        with _CACHE_LOCK:
            cached = _INDEX_CACHE.get((str(root), options_key))
        if cached is not None and cached[0] == signature:
            return cached[1]
    files: dict[str, dict] = {}
    texts: dict[str, str] = {}
    skipped: dict[str, str] = {}
    remaining = max_bytes
    for path in paths:
        language = _language(path)
        if language is None:
            continue
        raw, reason = _read_regular(root, path, min(max_file_bytes, max(0, remaining)))
        if raw is None:
            if reason not in ("missing", "unsafe path"):
                skipped[path] = reason or "unreadable"
            continue
        if _looks_binary(raw):
            skipped[path] = "binary"
            continue
        remaining -= len(raw)
        sha = _sha(raw)
        parsed = _parse_cached(path, language, raw, sha)
        files[path] = {"language": language, "size": len(raw), "sha": sha,
                       "symbols": parsed.symbols, "imports": parsed.imports, "refs": parsed.refs,
                       "errors": parsed.errors}
        texts[path] = raw.decode("utf-8", "replace")
    edges, kinds = _build_graph(files)
    counts: dict[str, int] = {}
    by_language: dict[str, int] = {}
    for record in files.values():
        by_language[record["language"]] = by_language.get(record["language"], 0) + 1
        for symbol in record["symbols"]:
            counts[symbol["kind"]] = counts.get(symbol["kind"], 0) + 1
    stats = {
        "files": len(files),
        "bytes": sum(r["size"] for r in files.values()),
        "symbols": sum(counts.values()),
        "symbol_kinds": counts,
        "languages": by_language,
        "edges": sum(len(targets) for targets in edges.values()),
        "skipped": len(skipped),
    }
    index = CodeIndex(root, files, edges, kinds, skipped, stats)
    index.texts = texts
    if cache:
        with _CACHE_LOCK:
            if len(_INDEX_CACHE) >= MAX_INDEX_CACHE:
                _INDEX_CACHE.clear()
            _INDEX_CACHE[(str(root), options_key)] = (signature, index)
    return index


def clear_caches() -> None:
    with _CACHE_LOCK:
        _PARSE_CACHE.clear()
        _INDEX_CACHE.clear()
