"""Structural AST / token-pattern search with metavariables.

Python patterns are parsed with the standard library ``ast`` module and
matched structurally: ``$name`` matches a node or identifier (repeated names
must match the same text), ``$*name`` in a statement list matches zero or
more statements. Other languages use a bounded token-pattern matcher where
``$name`` matches one token or balanced bracket group and ``$*name`` matches
any token span. Results are advisory search hits, never executable code.
"""
from __future__ import annotations

import ast
import re

from .codeparse import Token, tokenize
from .engine import UsageError
from .codeindex import CodeIndex

MAX_MATCHES_DEFAULT = 20
MAX_MATCHES = 200
MAX_PATTERN = 4000
MAX_SNIPPET_LINES = 24
MAX_SNIPPET_CHARS = 2400

_VAR = "__cp_var_"
_STAR = "__cp_star_"
_IGNORED_FIELDS = {"ctx", "type_comment", "type_ignores", "type_params"}
_OPTIONAL_FIELDS = {"annotation", "returns", "decorator_list", "cause"}


def _scan_python_pattern(pattern: str) -> str:
    """Replace $name / $*name with valid identifiers outside strings/comments."""
    out: list[str] = []
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c in "'\"":
            quote = c
            if pattern[i:i + 3] == quote * 3:
                end = pattern.find(quote * 3, i + 3)
                end = n if end < 0 else end + 3
            else:
                j = i + 1
                while j < n:
                    if pattern[j] == "\\":
                        j += 2
                        continue
                    if pattern[j] == quote or pattern[j] == "\n":
                        j += 1
                        break
                    j += 1
                end = j
            out.append(pattern[i:end])
            i = end
            continue
        if c == "#":
            j = pattern.find("\n", i)
            end = n if j < 0 else j
            out.append(pattern[i:end])
            i = end
            continue
        if c == "$":
            star = i + 1 < n and pattern[i + 1] == "*"
            start = i + 2 if star else i + 1
            m = re.match(r"[A-Za-z_][A-Za-z0-9_]*", pattern[start:])
            if m:
                name = m.group(0)
                out.append((_STAR if star else _VAR) + name)
                i = start + len(name)
                continue
        out.append(c)
        i += 1
    return "".join(out)


def _wild(value: str) -> tuple[str, str] | None:
    """Return (kind, name) for a generated wildcard identifier, else None."""
    if isinstance(value, str):
        if value.startswith(_STAR):
            return "star", value[len(_STAR):]
        if value.startswith(_VAR):
            return "var", value[len(_VAR):]
    return None


def _capture(captures: dict, name: str, value: str) -> bool:
    if not name:
        return True
    if name in captures:
        return captures[name] == value
    captures[name] = value
    return True


def _node_text(node: ast.AST) -> str:
    try:
        return ast.dump(node, annotate_fields=False, include_attributes=False)
    except (RecursionError, ValueError):
        return type(node).__name__


def _match_sequence(pats: list, nodes: list, captures: dict) -> int | None:
    """Match pattern statements against a prefix of ``nodes``.

    Returns the number of source statements consumed, or None. Star patterns
    are non-greedy so following literal statements anchor the match.
    """
    def rec(pi: int, ni: int) -> int | None:
        if pi == len(pats):
            return ni
        pat = pats[pi]
        star = _is_star_stmt(pat)
        if star:
            name = star
            for take in range(0, len(nodes) - ni + 1):
                saved = dict(captures)
                if name:
                    value = "|".join(_node_text(x) for x in nodes[ni:ni + take])
                    if not _capture(captures, name, value):
                        captures.clear()
                        captures.update(saved)
                        continue
                consumed = rec(pi + 1, ni + take)
                if consumed is not None:
                    return consumed
                captures.clear()
                captures.update(saved)
            return None
        if ni >= len(nodes):
            return None
        saved = dict(captures)
        if _match_node(pat, nodes[ni], captures):
            consumed = rec(pi + 1, ni + 1)
            if consumed is not None:
                return consumed
        captures.clear()
        captures.update(saved)
        return None

    return rec(0, 0)


def _match_list(pats: list, nodes: list, captures: dict) -> bool:
    if not isinstance(nodes, list):
        return False
    has_star = any(_is_star_stmt(p) for p in pats)
    if not has_star:
        if len(pats) != len(nodes):
            return False
        for p, n in zip(pats, nodes):
            if not _match_node(p, n, captures):
                return False
        return True

    def rec(pi: int, ni: int) -> bool:
        if pi == len(pats):
            return ni == len(nodes)
        pat = pats[pi]
        star = _is_star_stmt(pat)
        if star:
            name = star
            rest = pats[pi + 1:]
            for take in range(0, len(nodes) - ni + 1):
                saved = dict(captures)
                if name:
                    value = "|".join(_node_text(x) for x in nodes[ni:ni + take])
                    if not _capture(captures, name, value):
                        captures.clear()
                        captures.update(saved)
                        continue
                if _match_list(rest, nodes[ni + take:], captures):
                    return True
                captures.clear()
                captures.update(saved)
            return False
        if ni >= len(nodes):
            return False
        saved = dict(captures)
        if _match_node(pat, nodes[ni], captures):
            if rec(pi + 1, ni + 1):
                return True
        captures.clear()
        captures.update(saved)
        return False

    return rec(0, 0)


def _is_star_stmt(node) -> str | None:
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Name):
        wild = _wild(node.value.id)
        if wild and wild[0] == "star":
            return wild[1]
    return None


def _is_var_stmt(node) -> str | None:
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Name):
        wild = _wild(node.value.id)
        if wild and wild[0] == "var":
            return wild[1]
    return None


def _match_node(pattern, node, captures: dict) -> bool:
    if pattern is None:
        return node is None
    if isinstance(pattern, str):
        wild = _wild(pattern)
        if wild and wild[0] == "var":
            if not isinstance(node, str):
                return False
            return _capture(captures, wild[1], node)
        return pattern == node
    if isinstance(pattern, ast.Name):
        wild = _wild(pattern.id)
        if wild and wild[0] == "var":
            if isinstance(node, ast.Name):
                value = node.id
            elif isinstance(node, ast.arg):
                value = node.arg
            elif isinstance(node, ast.alias):
                value = node.name
            else:
                value = _node_text(node)
            return _capture(captures, wild[1], value)
    var_stmt = _is_var_stmt(pattern)
    if var_stmt is not None:
        if not isinstance(node, ast.stmt):
            return False
        return _capture(captures, var_stmt, _node_text(node))
    if isinstance(pattern, ast.arg):
        wild = _wild(pattern.arg)
        if wild and wild[0] == "var":
            if not isinstance(node, ast.arg):
                return False
            return _capture(captures, wild[1], node.arg)
    if isinstance(pattern, ast.AST) and not isinstance(node, ast.AST):
        return False
    if not isinstance(pattern, ast.AST) or not isinstance(node, ast.AST):
        return pattern == node
    if type(pattern) is not type(node):
        return False
    if isinstance(pattern, ast.Constant):
        if pattern.value is Ellipsis:  # `...` is a constant wildcard
            return True
        return type(pattern.value) is type(node.value) and pattern.value == node.value
    if isinstance(pattern, ast.Attribute) and not isinstance(pattern.attr, str):
        return False
    for field in getattr(pattern, "_fields", ()):
        if field in _IGNORED_FIELDS:
            continue
        pval = getattr(pattern, field, None)
        nval = getattr(node, field, None)
        if pval is None and field in _OPTIONAL_FIELDS:
            continue
        if field in _OPTIONAL_FIELDS and pval == []:
            continue
        if field in ("defaults", "kw_defaults") and pval == []:
            continue
        if isinstance(pval, list):
            if not isinstance(nval, list) or not _match_list(pval, nval, captures):
                return False
        elif isinstance(pval, ast.AST):
            if not _match_node(pval, nval, captures):
                return False
        else:
            if not _match_node(pval, nval, captures):
                return False
    return True


def _snippet(lines: list[str], line: int, end_line: int) -> str:
    start = max(1, line)
    end = min(len(lines), max(end_line, line))
    if end - start + 1 > MAX_SNIPPET_LINES:
        end = start + MAX_SNIPPET_LINES - 1
    text = "\n".join(lines[start - 1:end])
    if len(text) > MAX_SNIPPET_CHARS:
        text = text[:MAX_SNIPPET_CHARS - 3] + "..."
    return text


def _enclosing(symbols: list[dict], line: int, end_line: int) -> dict | None:
    best = None
    best_span = 10 ** 9
    for symbol in symbols:
        if symbol["line"] <= line and end_line <= symbol["end_line"]:
            span = symbol["end_line"] - symbol["line"]
            if span < best_span:
                best, best_span = symbol, span
    return best


def _python_search(index: CodeIndex, pattern: str, language: str | None,
                   limit: int) -> list[dict]:
    converted = _scan_python_pattern(pattern)
    try:
        tree = ast.parse(converted)
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise UsageError(f"invalid Python structural pattern: {type(exc).__name__}: {exc}") from None
    if not tree.body:
        raise UsageError("structural pattern is empty")
    module_pattern = tree.body
    results: list[dict] = []
    seen: set[tuple] = set()
    for path in sorted(index.files):
        record = index.files[path]
        if record["language"] != "python":
            continue
        text = index.texts.get(path, "")
        if not text:
            continue
        try:
            source_tree = ast.parse(text, filename=path)
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            continue
        lines = text.splitlines()
        symbols = index.file_symbols(path)
        candidates: list[tuple[int, int, dict]] = []  # (line, end_line, captures)
        if len(module_pattern) == 1:
            pat = module_pattern[0]
            pat_type = type(pat)
            for node in ast.walk(source_tree):
                if type(node) is not pat_type:
                    continue
                captures: dict = {}
                if _match_node(pat, node, captures):
                    line = getattr(node, "lineno", 1)
                    end_line = getattr(node, "end_lineno", line) or line
                    candidates.append((line, end_line, {k: v for k, v in captures.items() if k}))
        else:
            # Multiple statements: match against every statement list in the tree.
            for node in ast.walk(source_tree):
                for field in ("body", "orelse", "finalbody"):
                    block = getattr(node, field, None)
                    if not isinstance(block, list) or not block or not all(isinstance(x, ast.stmt) for x in block):
                        continue
                    # Match the pattern as a contiguous subsequence starting anywhere.
                    for offset in range(len(block)):
                        captures: dict = {}
                        consumed = _match_sequence(module_pattern, block[offset:], captures)
                        if consumed:
                            matched = block[offset:offset + consumed]
                            line = getattr(matched[0], "lineno", 1)
                            end_line = max(getattr(x, "end_lineno", getattr(x, "lineno", line)) or line for x in matched)
                            candidates.append((line, end_line, {k: v for k, v in captures.items() if k}))
        unique: dict[tuple, dict] = {}
        for line, end_line, captures in candidates:
            unique.setdefault((line, end_line), captures)
        for (line, end_line), captures in sorted(unique.items()):
            if len(results) >= limit:
                return results
            symbol = _enclosing(symbols, line, end_line)
            key = (path, line, end_line, symbol["qualname"] if symbol else "")
            if key in seen:
                continue
            seen.add(key)
            results.append({
                "path": path, "language": "python", "line": line, "end_line": end_line,
                "symbol": symbol["qualname"] if symbol else "", "kind": symbol["kind"] if symbol else "",
                "snippet": _snippet(lines, line, end_line), "engine": "ast", "captures": captures,
            })
    return results


# ---------------------------------------------------------------------------
# Token-pattern matcher for non-Python languages


def _pattern_elements(pattern: str, language: str) -> list[tuple[str, str]]:
    if len(pattern) > MAX_PATTERN:
        raise UsageError("structural pattern is too long")
    converted = re.sub(r"\$\*([A-Za-z_][A-Za-z0-9_]*)", lambda m: "__cp_star_" + m.group(1), pattern)
    converted = re.sub(r"\$([A-Za-z_][A-Za-z0-9_]*)", lambda m: "__cp_var_" + m.group(1), converted)
    tokens = tokenize(converted, language)
    elements: list[tuple[str, str]] = []
    for tok in tokens:
        wild = _wild(tok.value) if tok.kind == "ident" else None
        if wild:
            elements.append(wild)
        else:
            elements.append(("lit", tok.value))
    if not elements:
        raise UsageError("structural pattern is empty")
    return elements


def _token_matches(index: CodeIndex, pattern: str, language: str, limit: int) -> list[dict]:
    elements = _pattern_elements(pattern, language)
    results: list[dict] = []
    seen: set[tuple] = set()
    for path in sorted(index.files):
        record = index.files[path]
        if record["language"] != language:
            continue
        text = index.texts.get(path, "")
        if not text:
            continue
        tokens = tokenize(text, language)
        if not tokens:
            continue
        match = _match_brackets_local(tokens)
        lines = text.splitlines()
        symbols = index.file_symbols(path)
        n = len(tokens)
        start = 0
        while start < n:
            captures: dict = {}
            end = _match_elements(elements, 0, tokens, start, match, captures)
            if end is None:
                start += 1
                continue
            end_idx = end - 1
            if end_idx < start:
                start += 1
                continue
            line, end_line = tokens[start].line, tokens[end_idx].line
            symbol = _enclosing(symbols, line, end_line)
            key = (path, line, end_line, symbol["qualname"] if symbol else "")
            if key not in seen:
                seen.add(key)
                results.append({
                    "path": path, "language": language, "line": line, "end_line": end_line,
                    "symbol": symbol["qualname"] if symbol else "", "kind": symbol["kind"] if symbol else "",
                    "snippet": _snippet(lines, line, end_line), "engine": "tokens",
                    "captures": {k: v for k, v in captures.items() if v},
                })
                if len(results) >= limit:
                    return results
            start = max(end, start + 1)
    return results


def _match_brackets_local(tokens: list[Token]) -> dict[int, int]:
    pairs = {")": "(", "]": "[", "}": "{"}
    stack: list[tuple[str, int]] = []
    match: dict[int, int] = {}
    for idx, tok in enumerate(tokens):
        if tok.kind != "punct":
            continue
        if tok.value in "([{":
            stack.append((tok.value, idx))
        elif tok.value in ")]}":
            want = pairs[tok.value]
            for pos in range(len(stack) - 1, -1, -1):
                if stack[pos][0] == want:
                    opener = stack[pos][1]
                    del stack[pos:]
                    match[opener] = idx
                    match[idx] = opener
                    break
    return match


def _unit_end(tokens: list[Token], idx: int, match: dict[int, int]) -> int:
    tok = tokens[idx]
    if tok.kind == "punct" and tok.value in "([{" and idx in match:
        return match[idx] + 1
    return idx + 1


def _match_elements(elements: list[tuple[str, str]], pi: int, tokens: list[Token], ti: int,
                    match: dict[int, int], captures: dict) -> int | None:
    if pi == len(elements):
        return ti
    kind, value = elements[pi]
    if kind == "lit":
        if ti >= len(tokens) or tokens[ti].value != value:
            return None
        return _match_elements(elements, pi + 1, tokens, ti + 1, match, captures)
    if kind == "var":
        if ti >= len(tokens):
            return None
        end = _unit_end(tokens, ti, match)
        text = " ".join(t.value for t in tokens[ti:end])
        saved = dict(captures)
        if value and value in captures and captures[value] != text:
            return None
        if value:
            captures[value] = text
        result = _match_elements(elements, pi + 1, tokens, end, match, captures)
        if result is None:
            captures.clear()
            captures.update(saved)
        return result
    # star: lazy match of zero or more tokens until the rest matches
    rest = elements[pi + 1:]
    if not rest:
        if value:
            captures[value] = " ".join(t.value for t in tokens[ti:])
        return len(tokens)
    for stop in range(ti, len(tokens) + 1):
        saved = dict(captures)
        if value:
            text = " ".join(t.value for t in tokens[ti:stop])
            if value in captures and captures[value] != text:
                captures.clear()
                captures.update(saved)
                continue
            captures[value] = text
        result = _match_elements(elements, pi + 1, tokens, stop, match, captures)
        if result is not None:
            return result
        captures.clear()
        captures.update(saved)
    return None


def ast_search(index: CodeIndex, pattern: str, language: str | None = None,
               limit: int = MAX_MATCHES_DEFAULT) -> dict:
    if not isinstance(pattern, str) or not pattern.strip():
        raise UsageError("structural pattern is required")
    if len(pattern) > MAX_PATTERN:
        raise UsageError("structural pattern is too long")
    limit = max(1, min(int(limit), MAX_MATCHES))
    if language is not None:
        from .codeparse import normalize_language
        language = normalize_language(language)
    if language == "python":
        matches = _python_search(index, pattern, language, limit)
        engine = "ast"
    elif language in ("javascript", "typescript", "rust", "go", "csharp", "java", "c", "cpp"):
        matches = _token_matches(index, pattern, language, limit)
        engine = "tokens"
    else:
        # No language given: Python gets the real AST matcher; every other
        # supported language is searched with the token matcher. A pattern
        # that is valid Python but not in the token languages (or vice versa)
        # must not fail the whole cross-language search.
        matches = []
        try:
            matches.extend(_python_search(index, pattern, "python", limit))
        except UsageError:
            pass
        if len(matches) < limit:
            try:
                for lang in ("typescript", "javascript", "rust", "go", "csharp", "java", "c", "cpp"):
                    if len(matches) >= limit:
                        break
                    found = _token_matches(index, pattern, lang, limit - len(matches))
                    matches.extend(found)
            except UsageError:
                pass
        matches.sort(key=lambda item: (item["path"], item["line"]))
        matches = matches[:limit]
        engine = "ast+tokens"
    return {"pattern": pattern, "language": language or "all", "engine": engine,
            "matches": matches, "count": len(matches), "truncated": len(matches) >= limit}
