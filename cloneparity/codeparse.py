"""Zero-dependency structural parsers for the code-understanding engine.

Python is parsed with the standard library ``ast`` module. Other languages
use a small, bounded lexer and a declaration recognizer over the token
stream. Nothing here imports, compiles or executes project code, and every
input is treated as untrusted bytes decoded with replacement.

Extracted facts are deliberately plain JSON-compatible dictionaries:
symbols with qualified names, signatures and line spans, imports, and calls
per enclosing symbol. That keeps them cacheable and portable between the
Python reference implementation and optional native accelerators.
"""
from __future__ import annotations

import ast
import heapq
import re
from dataclasses import dataclass, field

LANGUAGE_BY_SUFFIX = {
    ".py": "python", ".pyi": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript", ".tsx": "typescript",
    ".rs": "rust",
    ".go": "go",
    ".cs": "csharp",
    ".java": "java",
    ".c": "c", ".h": "c",
    ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".hpp": "cpp", ".hh": "cpp",
    ".rb": "ruby",
    ".md": "markdown", ".markdown": "markdown",
}

LANGUAGE_BY_NAME = {
    "py": "python", "python": "python",
    "js": "javascript", "javascript": "javascript", "jsx": "javascript",
    "ts": "typescript", "typescript": "typescript", "tsx": "typescript",
    "rs": "rust", "rust": "rust",
    "go": "go", "golang": "go",
    "cs": "csharp", "csharp": "csharp", "c#": "csharp",
    "java": "java",
    "c": "c", "h": "c",
    "cpp": "cpp", "c++": "cpp", "cc": "cpp",
    "rb": "ruby", "ruby": "ruby",
    "md": "markdown", "markdown": "markdown",
}

MAX_SIGNATURE = 240
MAX_DOC = 240
MAX_SYMBOLS_PER_FILE = 4000
MAX_TOKENS_PER_FILE = 250000

# Control and modifier words that look like calls or declarations but are not.
_CALL_KEYWORDS = {
    "if", "for", "while", "switch", "catch", "return", "sizeof", "typeof", "new",
    "delete", "throw", "case", "do", "else", "elif", "with", "assert", "yield",
    "await", "in", "of", "is", "not", "and", "or", "match", "fn", "func",
    "function", "def", "class", "struct", "enum", "impl", "trait", "interface",
    "import", "from", "use", "mod", "pub", "let", "const", "var", "type",
    "macro_rules", "where", "super", "self", "crate", "this", "as", "unsafe",
    "extern", "static", "public", "private", "protected", "internal", "virtual",
    "override", "abstract", "sealed", "readonly", "async", "synchronized",
}

_JS_KEYWORDS = {
    "if", "for", "while", "switch", "catch", "return", "function", "class",
    "const", "let", "var", "new", "typeof", "instanceof", "delete", "void",
    "throw", "try", "else", "do", "case", "default", "break", "continue",
    "import", "export", "from", "as", "await", "yield", "extends", "implements",
    "interface", "type", "enum", "namespace", "declare", "abstract", "public",
    "private", "protected", "static", "readonly", "async", "get", "set",
    "super", "this", "in", "of", "with", "debugger",
}

_JS_METHOD_EXCLUDE = _JS_KEYWORDS | {"if", "for", "while", "switch", "catch", "function"}

_CSHARP_MODIFIERS = {
    "public", "private", "protected", "internal", "static", "async", "virtual",
    "override", "abstract", "sealed", "extern", "unsafe", "new", "partial",
    "readonly", "ref", "const", "volatile", "required", "file",
}

_RUST_MODIFIERS = {"pub", "async", "unsafe", "const", "extern", "default", "auto"}

_JAVA_MODIFIERS = {
    "public", "private", "protected", "static", "final", "abstract", "synchronized",
    "native", "strictfp", "default", "transient", "volatile", "sealed", "non-sealed",
}


@dataclass
class ParsedFile:
    path: str
    language: str
    symbols: list[dict] = field(default_factory=list)
    imports: list[dict] = field(default_factory=list)
    refs: list[list[str]] = field(default_factory=list)  # [caller qualname or "", callee name]
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"path": self.path, "language": self.language, "symbols": self.symbols,
                "imports": self.imports, "refs": self.refs, "errors": self.errors}

    @classmethod
    def from_dict(cls, data: dict) -> "ParsedFile":
        return cls(path=data["path"], language=data["language"], symbols=data.get("symbols", []),
                   imports=data.get("imports", []), refs=data.get("refs", []),
                   errors=data.get("errors", []))


def language_for(path: str) -> str | None:
    lower = path.lower()
    dot = lower.rfind(".")
    if dot < 0:
        return None
    return LANGUAGE_BY_SUFFIX.get(lower[dot:])


def normalize_language(value: str | None) -> str | None:
    if not value:
        return None
    key = value.strip().lower()
    return LANGUAGE_BY_NAME.get(key, key)


def _clip(text: str, limit: int = MAX_SIGNATURE) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _doc_first_line(text: str | None) -> str:
    if not text:
        return ""
    for line in text.strip().splitlines():
        line = line.strip()
        if line:
            return _clip(line, MAX_DOC)
    return ""


def _symbol(name: str, qualname: str, kind: str, line: int, end_line: int,
            signature: str = "", doc: str = "", parent: str = "") -> dict:
    return {"name": name, "qualname": qualname, "kind": kind, "line": max(1, line),
            "end_line": max(line, end_line), "signature": _clip(signature), "doc": _clip(doc, MAX_DOC),
            "parent": parent}


# ---------------------------------------------------------------------------
# Python: standard-library AST


def _py_signature(node: ast.AST, name: str) -> str:
    try:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = ast.unparse(node.args)
            prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            ret = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
            return f"{prefix} {name}({args}){ret}"
        if isinstance(node, ast.ClassDef):
            bases = [ast.unparse(base) for base in node.bases]
            bases += [ast.unparse(kw.value) for kw in node.keywords if kw.arg == "metaclass"]
            return f"class {name}" + (f"({', '.join(bases)})" if bases else "")
    except (RecursionError, ValueError, TypeError, AttributeError):
        pass
    return name


def _py_callees(node: ast.AST) -> list[str]:
    """Collect calls evaluated in this scope, not inside nested defs/classes.

    Nested functions and classes are indexed as their own symbols and their
    calls are attributed to those symbols, so an outer function must not
    inherit every call from its nested scopes.
    """
    names: list[str] = []
    seen: set[str] = set()
    stack = list(reversed(list(ast.iter_child_nodes(node))))
    while stack:
        child = stack.pop()
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(child, ast.Call):
            fn = child.func
            if isinstance(fn, ast.Name):
                name = fn.id
            elif isinstance(fn, ast.Attribute):
                name = fn.attr
            else:
                name = ""
            if name and name not in seen:
                seen.add(name)
                names.append(name)
        stack.extend(reversed(list(ast.iter_child_nodes(child))))
    return names


def _python_fallback(path: str, text: str, parsed: ParsedFile) -> None:
    """Best-effort declarations/imports for a file the AST parser rejected.

    This is a line-oriented fallback, not a full parse: it recovers top-level
    and nested ``class``/``def`` declarations and imports so a single syntax
    error does not make an otherwise navigable file invisible.
    """
    lines = text.splitlines()
    if not lines:
        return
    indents: list[int | None] = []
    for line in lines:
        stripped = line.strip()
        indents.append(len(line) - len(line.lstrip()) if stripped else None)
    # For each line, the next non-blank line with indentation <= this line.
    next_le = [len(lines)] * len(lines)
    stack: list[int] = []
    for idx in range(len(lines) - 1, -1, -1):
        indent = indents[idx]
        if indent is None:
            continue
        while stack and (indents[stack[-1]] is not None and indents[stack[-1]] > indent):
            stack.pop()
        next_le[idx] = stack[-1] if stack else len(lines)
        stack.append(idx)

    def end_line(start: int) -> int:
        j = next_le[start]
        while j > start + 1 and not lines[j - 1].strip():
            j -= 1
        return max(start + 1, j)

    scope_stack: list[tuple[int, str, str]] = []  # (indent, qualname, kind)
    for idx, line in enumerate(lines):
        if len(parsed.symbols) >= MAX_SYMBOLS_PER_FILE:
            break
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = indents[idx] or 0
        while scope_stack and indent <= scope_stack[-1][0]:
            scope_stack.pop()
        parent_qual = scope_stack[-1][1] if scope_stack else ""
        parent_kind = scope_stack[-1][2] if scope_stack else ""
        match = re.match(r"^(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\(", stripped)
        if match:
            name = match.group(1)
            qual = f"{parent_qual}.{name}" if parent_qual else name
            kind = "method" if parent_kind == "class" else "function"
            sig = _clip(stripped.rstrip(":").rstrip())
            parsed.symbols.append(_symbol(name, qual, kind, idx + 1, end_line(idx), sig, "", parent_qual))
            scope_stack.append((indent, qual, kind))
            continue
        match = re.match(r"^class\s+([A-Za-z_]\w*)", stripped)
        if match:
            name = match.group(1)
            qual = f"{parent_qual}.{name}" if parent_qual else name
            sig = _clip(stripped.rstrip(":").rstrip())
            parsed.symbols.append(_symbol(name, qual, "class", idx + 1, end_line(idx), sig, "", parent_qual))
            scope_stack.append((indent, qual, "class"))
            continue
        match = re.match(r"^import\s+(.+)", stripped)
        if match:
            for part in match.group(1).split(","):
                module = part.strip().split(" as ")[0].strip()
                if module:
                    parsed.imports.append({"module": module, "level": 0, "names": []})
            continue
        match = re.match(r"^from\s+(\.*[\w.]*)\s+import\s+(.+)", stripped)
        if match:
            module = match.group(1)
            level = len(module) - len(module.lstrip("."))
            names = [part.strip().split(" as ")[0].strip()
                     for part in match.group(2).strip("()").split(",")]
            parsed.imports.append({"module": module.lstrip("."), "level": level,
                                   "names": [name for name in names if name]})


def parse_python(path: str, text: str) -> ParsedFile:
    parsed = ParsedFile(path=path, language="python")
    try:
        tree = ast.parse(text, filename=path)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        parsed.errors.append(type(exc).__name__)
        try:
            _python_fallback(path, text, parsed)
        except (RecursionError, MemoryError):
            pass
        return parsed
    imports: list[dict] = []

    def scan_expr(node: ast.AST | None, frame: tuple[str, set[str]] | None) -> None:
        """Collect calls in one expression subtree for the current function scope."""
        if node is None or frame is None:
            return
        owner, seen = frame
        stack = [node]
        while stack:
            current = stack.pop()
            if type(current) is ast.Call:
                fn = current.func
                if type(fn) is ast.Name:
                    name = fn.id
                elif type(fn) is ast.Attribute:
                    name = fn.attr
                else:
                    name = ""
                if name and name not in seen:
                    seen.add(name)
                    parsed.refs.append([owner, name])
            for field in current._fields:
                value = getattr(current, field, None)
                if isinstance(value, ast.AST):
                    stack.append(value)
                elif type(value) is list:
                    for item in value:
                        if isinstance(item, ast.AST):
                            stack.append(item)

    def walk_child(child: ast.AST, prefix: str, parent: str, parent_kind: str,
                   frame: tuple[str, set[str]] | None) -> None:
        if isinstance(child, ast.stmt):
            walk_stmt(child, prefix, parent, parent_kind, frame)
        elif isinstance(child, ast.ExceptHandler) or type(child).__name__ == "match_case":
            # Handlers and match cases are not statements themselves but own
            # statement bodies (and optional expressions/patterns).
            for sub in ast.iter_child_nodes(child):
                walk_child(sub, prefix, parent, parent_kind, frame)
        else:
            scan_expr(child, frame)

    def walk_stmt(node: ast.stmt, prefix: str, parent: str, parent_kind: str,
                  frame: tuple[str, set[str]] | None) -> None:
        if len(parsed.symbols) >= MAX_SYMBOLS_PER_FILE:
            return
        node_type = type(node)
        if node_type is ast.Import:
            for alias in node.names:
                imports.append({"module": alias.name, "level": 0, "names": []})
            return
        if node_type is ast.ImportFrom:
            imports.append({"module": node.module or "", "level": node.level,
                            "names": [alias.name for alias in node.names]})
            return
        if node_type is ast.ClassDef:
            qual = f"{prefix}.{node.name}" if prefix else node.name
            parsed.symbols.append(_symbol(
                node.name, qual, "class", node.lineno,
                getattr(node, "end_lineno", node.lineno) or node.lineno,
                _py_signature(node, node.name), _doc_first_line(ast.get_docstring(node)), parent))
            for base in node.bases:
                if type(base) is ast.Name:
                    parsed.refs.append([qual, base.id])
            for child in node.body:
                walk_stmt(child, qual, qual, "class", None)
            return
        if node_type is ast.FunctionDef or node_type is ast.AsyncFunctionDef:
            qual = f"{prefix}.{node.name}" if prefix else node.name
            kind = "method" if parent_kind == "class" else "function"
            parsed.symbols.append(_symbol(
                node.name, qual, kind, node.lineno,
                getattr(node, "end_lineno", node.lineno) or node.lineno,
                _py_signature(node, node.name), _doc_first_line(ast.get_docstring(node)), parent))
            function_frame = (qual, set())
            for decorator in node.decorator_list:
                scan_expr(decorator, function_frame)
            scan_expr(node.args, function_frame)
            if node.returns is not None:
                scan_expr(node.returns, function_frame)
            # Nested functions/classes are indexed with their enclosing qualified
            # name and get their own call frame, so an outer function does not
            # inherit calls from nested scopes.
            for child in node.body:
                walk_stmt(child, qual, qual, kind, function_frame)
            return
        # Any other statement (if/for/while/with/try/match/...) may contain
        # nested declarations, imports and calls.
        for child in ast.iter_child_nodes(node):
            walk_child(child, prefix, parent, parent_kind, frame)

    try:
        for statement in tree.body:
            walk_stmt(statement, "", "", "", None)
    except (RecursionError, MemoryError):
        parsed.errors.append("RecursionError")
    parsed.imports = imports
    return parsed

# ---------------------------------------------------------------------------
# Lexer for brace-delimited languages


@dataclass(frozen=True)
class Token:
    kind: str   # ident, number, string, punct
    value: str
    line: int
    start: int
    end: int


_REGEX_PREFIX = {"=", "(", "[", "{", ",", ";", ":", "!", "&", "|", "?", "=>", "return", "case", "throw", "typeof"}


def tokenize(text: str, language: str = "") -> list[Token]:
    """Tokenize source without executing it, bounded by MAX_TOKENS_PER_FILE."""
    tokens: list[Token] = []
    i, line, n = 0, 1, len(text)
    allow_regex = language in ("javascript", "typescript")
    while i < n:
        if len(tokens) >= MAX_TOKENS_PER_FILE:
            break
        c = text[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        if c in " \t\r\f\v":
            i += 1
            continue
        if c == "/" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "/":
                j = text.find("\n", i + 2)
                i = n if j < 0 else j
                continue
            if nxt == "*":
                j = text.find("*/", i + 2)
                chunk = text[i:j + 2] if j >= 0 else text[i:]
                line += chunk.count("\n")
                i = n if j < 0 else j + 2
                continue
        # Rust raw strings r#"..."# / br#"..."#
        if language == "rust" and c in "rb" and i + 1 < n:
            m = re.match(r"[rb]?r(#*)\"", text[i:i + 8])
            if m:
                hashes = m.group(1)
                start = i
                i += m.end()
                closing = '"' + hashes
                j = text.find(closing, i)
                end = n if j < 0 else j + len(closing)
                line_start = line
                line += text[start:end].count("\n")
                tokens.append(Token("string", text[start:end], line_start, start, end))
                i = end
                continue
        if c in "'\"`":
            quote = c
            start, line_start = i, line
            i += 1
            if language == "rust" and quote == "'":
                # Rust lifetime 'a vs char literal 'x'; only treat as string when closed.
                if i < n and (text[i].isalpha() or text[i] == "_") and (i + 1 >= n or text[i + 1] != "'"):
                    tokens.append(Token("punct", "'", line_start, start, start + 1))
                    i = start + 1
                    continue
            while i < n:
                ch = text[i]
                if ch == "\\" and i + 1 < n:
                    if text[i + 1] == "\n":
                        line += 1
                    i += 2
                    continue
                if ch == quote:
                    i += 1
                    break
                if ch == "\n":
                    line += 1
                    if quote != "`":
                        break
                i += 1
            tokens.append(Token("string", text[start:i], line_start, start, i))
            continue
        if c.isalpha() or c == "_" or (c == "$" and i + 1 < n and (text[i + 1].isalpha() or text[i + 1] == "_")):
            start = i
            i += 1
            while i < n and (text[i].isalnum() or text[i] == "_"):
                i += 1
            tokens.append(Token("ident", text[start:i], line, start, i))
            continue
        if c.isdigit():
            start = i
            i += 1
            while i < n and (text[i].isalnum() or text[i] in "._"):
                i += 1
            tokens.append(Token("number", text[start:i], line, start, i))
            continue
        # JavaScript regex literal heuristic, only in expression position.
        if allow_regex and c == "/" and tokens and (
                tokens[-1].kind == "punct" and tokens[-1].value in _REGEX_PREFIX
                or tokens[-1].kind == "ident" and tokens[-1].value in _REGEX_PREFIX):
            j = i + 1
            in_class = False
            ok = False
            while j < n and text[j] != "\n":
                ch = text[j]
                if ch == "\\":
                    j += 2
                    continue
                if ch == "[":
                    in_class = True
                elif ch == "]":
                    in_class = False
                elif ch == "/" and not in_class:
                    j += 1
                    while j < n and text[j].isalpha():
                        j += 1
                    ok = True
                    break
                j += 1
            if ok:
                tokens.append(Token("string", text[i:j], line, i, j))
                i = j
                continue
        # Multi-character operators that matter for signatures.
        if i + 1 < n and text[i:i + 2] in ("=>", "->", "::", "==", "!=", "<=", ">=", "&&", "||", "+=", "-=", "*=", "/="):
            tokens.append(Token("punct", text[i:i + 2], line, i, i + 2))
            i += 2
            continue
        tokens.append(Token("punct", c, line, i, i + 1))
        i += 1
    return tokens


def _match_brackets(tokens: list[Token]) -> dict[int, int]:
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
            # Tolerate malformed input: unwind to the nearest matching opener.
            for pos in range(len(stack) - 1, -1, -1):
                if stack[pos][0] == want:
                    opener = stack[pos][1]
                    del stack[pos:]
                    match[opener] = idx
                    match[idx] = opener
                    break
    return match


class _Source:
    def __init__(self, path: str, text: str, language: str):
        self.path = path
        self.text = text
        self.language = language
        self.tokens = tokenize(text, language)
        self.match = _match_brackets(self.tokens)
        # Bracket nesting depth before each token, computed once so class-body
        # membership checks stay O(1) instead of rescanning the token prefix.
        depth_before: list[int] = []
        depth = 0
        for tok in self.tokens:
            depth_before.append(depth)
            if tok.kind == "punct":
                if tok.value in "([{":
                    depth += 1
                elif tok.value in ")]}":
                    depth = max(0, depth - 1)
        self.depth_before = depth_before

    def sig(self, start: int, end: int) -> str:
        if start < 0 or end >= len(self.tokens) or start > end:
            return ""
        a, b = self.tokens[start].start, self.tokens[end].end
        return _clip(self.text[a:b])

    def close(self, idx: int) -> int:
        return self.match.get(idx, idx)

    def next_of(self, idx: int, value: str, limit: int = 200) -> int:
        for j in range(idx, min(len(self.tokens), idx + limit)):
            if self.tokens[j].value == value:
                return j
        return -1


def _call_refs(src: _Source, symbols: list[dict]) -> list[list[str]]:
    """Calls per enclosing symbol, derived from identifier tokens followed by '('."""
    refs: list[list[str]] = []
    defs = {(s["line"], s["name"]) for s in symbols}
    spans = sorted(((s["line"], s["end_line"], s["qualname"]) for s in symbols), key=lambda x: (x[0], -x[1]))
    decl_before = {"function", "fn", "func", "def", "class", "struct", "enum", "trait",
                   "interface", "impl", "type", "macro_rules", "namespace", "module",
                   "public", "private", "protected", "static", "async", "pub", "unsafe"}
    tokens = src.tokens
    # Sweep call lines against symbol spans with a heap keyed by span length:
    # the shortest active span is the innermost enclosing symbol.
    heap: list[tuple[int, int, int, str]] = []
    span_pos = 0
    owner_line = -1
    owner_qual = ""
    for idx, tok in enumerate(tokens):
        if tok.kind != "ident" or tok.value in _CALL_KEYWORDS:
            continue
        if idx + 1 >= len(tokens) or tokens[idx + 1].value != "(":
            continue
        if (tok.line, tok.value) in defs:
            continue
        prev = tokens[idx - 1] if idx else None
        if prev is not None and prev.kind == "ident" and prev.value in decl_before:
            # `function foo(` / `fn foo(` / `pub fn foo(` are declarations, not calls.
            if prev.value not in ("async", "public", "private", "protected", "static", "pub", "unsafe"):
                continue
            if prev.value in ("pub", "unsafe") and idx >= 2 and tokens[idx - 2].value in ("fn", "func", "function"):
                continue
        line = tok.line
        if line != owner_line:
            while span_pos < len(spans) and spans[span_pos][0] <= line:
                start, end, qual = spans[span_pos]
                heapq.heappush(heap, (end - start, span_pos, end, qual))
                span_pos += 1
            while heap and heap[0][2] < line:
                heapq.heappop(heap)
            owner_qual = heap[0][3] if heap else ""
            owner_line = line
        refs.append([owner_qual, tok.value])
    return refs


# ---------------------------------------------------------------------------
# JavaScript / TypeScript


def parse_js(path: str, text: str, language: str) -> ParsedFile:
    parsed = ParsedFile(path=path, language=language)
    src = _Source(path, text, language)
    toks = src.tokens
    n = len(toks)
    imports: list[dict] = []
    symbols: list[dict] = []

    def add_symbol(name, qual, kind, start_idx, end_idx, sig_start, sig_end, parent=""):
        if not name or len(symbols) >= MAX_SYMBOLS_PER_FILE:
            return
        line = toks[start_idx].line
        end_line = toks[end_idx].line if 0 <= end_idx < n else line
        symbols.append(_symbol(name, qual, kind, line, end_line, src.sig(sig_start, sig_end), "", parent))

    # Imports: import ... from 'x'; import 'x'; require('x'); import('x');
    # re-exports: export ... from 'x'
    for i, tok in enumerate(toks):
        if tok.kind == "ident" and tok.value == "import" and i + 1 < n:
            nxt = toks[i + 1]
            if nxt.kind == "string":
                imports.append({"module": nxt.value[1:-1], "level": 0, "names": []})
                continue
            # Scan to `from 'x'` or semicolon/newline.
            for j in range(i + 1, min(n, i + 40)):
                if toks[j].kind == "ident" and toks[j].value == "from" and j + 1 < n and toks[j + 1].kind == "string":
                    imports.append({"module": toks[j + 1].value[1:-1], "level": 0, "names": []})
                    break
                if toks[j].value == ";":
                    break
        elif tok.kind == "ident" and tok.value == "export" and i + 1 < n:
            nxt = toks[i + 1].value
            is_reexport = nxt in ("{", "*") or (
                nxt == "type" and i + 2 < n and toks[i + 2].value in ("{", "*"))
            if is_reexport:
                for j in range(i + 1, min(n, i + 80)):
                    if toks[j].kind == "ident" and toks[j].value == "from" and j + 1 < n and toks[j + 1].kind == "string":
                        imports.append({"module": toks[j + 1].value[1:-1], "level": 0, "names": []})
                        break
                    if toks[j].value == ";":
                        break
        elif tok.kind == "ident" and tok.value in ("require", "import") and i + 1 < n and toks[i + 1].value == "(":
            if i + 2 < n and toks[i + 2].kind == "string":
                imports.append({"module": toks[i + 2].value[1:-1], "level": 0, "names": []})

    # Class bodies and declarations.
    class_ranges: list[tuple[int, int, str]] = []  # (body_open, body_close, qualname)
    i = 0
    while i < n:
        tok = toks[i]
        if tok.kind != "ident":
            i += 1
            continue
        value = tok.value
        if value == "class" and i + 1 < n and toks[i + 1].kind == "ident":
            name = toks[i + 1].value
            # Skip extends/implements clauses until the body brace.
            j = i + 2
            while j < n and toks[j].value not in ("{", ";"):
                j += 1
            if j < n and toks[j].value == "{":
                close = src.close(j)
                end_idx = close if close > j else j
                parent = _enclosing_range(class_ranges, i)
                qual = f"{parent}.{name}" if parent else name
                add_symbol(name, qual, "class", i, end_idx, i, min(j - 1, n - 1), parent)
                class_ranges.append((j, end_idx, qual))
                i = j + 1
                continue
        elif value == "interface" and i + 1 < n and toks[i + 1].kind == "ident":
            name = toks[i + 1].value
            j = i + 2
            while j < n and toks[j].value not in ("{", ";"):
                j += 1
            if j < n and toks[j].value == "{":
                close = src.close(j)
                end_idx = close if close > j else j
                parent = _enclosing_range(class_ranges, i)
                qual = f"{parent}.{name}" if parent else name
                add_symbol(name, qual, "interface", i, end_idx, i, min(j - 1, n - 1), parent)
                class_ranges.append((j, end_idx, qual))
                i = j + 1
                continue
        elif value in ("enum", "namespace") and i + 1 < n and toks[i + 1].kind == "ident":
            name = toks[i + 1].value
            j = src.next_of(i + 2, "{", 12)
            if j >= 0:
                close = src.close(j)
                end_idx = close if close > j else j
                parent = _enclosing_range(class_ranges, i)
                qual = f"{parent}.{name}" if parent else name
                add_symbol(name, qual, value, i, end_idx, i, j - 1, parent)
                class_ranges.append((j, end_idx, qual))
                i = j + 1
                continue
        elif value == "type" and i + 1 < n and toks[i + 1].kind == "ident":
            name = toks[i + 1].value
            j = src.next_of(i + 2, "=", 8)
            if j >= 0:
                # End at semicolon or line end.
                k = j + 1
                while k < n and toks[k].value != ";" and toks[k].line == toks[j].line:
                    k += 1
                parent = _enclosing_range(class_ranges, i)
                qual = f"{parent}.{name}" if parent else name
                add_symbol(name, qual, "type", i, max(i, k - 1), i, max(i, k - 1), parent)
                i = k
                continue
        elif value == "function" or (
                value == "async" and i + 1 < n and toks[i + 1].value == "function"):
            start = i
            j = i + 1 if value == "function" else i + 2
            if j < n and toks[j].value == "*":
                j += 1
            if j < n and toks[j].kind == "ident":
                name = toks[j].value
                param_open = j + 1
                if param_open < n and toks[param_open].value == "<":
                    param_open = _skip_js_type_params(toks, param_open, n)
                if param_open < n and toks[param_open].value == "(":
                    pclose = src.close(param_open)
                    if pclose > param_open:
                        brace = pclose + 1
                        # Optional return type annotation before the body.
                        while brace < n and toks[brace].value not in ("{", ";"):
                            if toks[brace].value == "(" and brace in src.match:
                                brace = src.match[brace] + 1
                                continue
                            brace += 1
                        if brace < n and toks[brace].value == "{":
                            close = src.close(brace)
                            end_idx = close if close > brace else brace
                        else:
                            end_idx = pclose
                        parent = _enclosing_range(class_ranges, i)
                        qual = f"{parent}.{name}" if parent else name
                        add_symbol(name, qual, "method" if parent else "function", i, end_idx, start, brace - 1, parent)
                        i = max(end_idx, i + 1)
                        continue
        # Arrow / function expression assigned to a variable: const name = (...) => ...
        if value in ("const", "let", "var") and i + 1 < n and toks[i + 1].kind == "ident":
            name = toks[i + 1].value
            j = i + 2
            if j < n and toks[j].value == ":":
                j += 2
            if j < n and toks[j].value == "=":
                k = j + 1
                is_async = k < n and toks[k].value == "async"
                if is_async:
                    k += 1
                if k < n and toks[k].value == "function":
                    k += 1
                    if k < n and toks[k].kind == "ident":
                        k += 1
                if k < n and toks[k].value == "<":
                    # Generic arrow function: `const compose = <T>(...) => ...`
                    k = _skip_js_type_params(toks, k, n)
                params_open = k
                if k < n and toks[k].value == "(":
                    pclose = src.close(k)
                    if pclose > k:
                        after = _js_arrow_after_params(toks, pclose, n)
                        if after >= 0 and toks[after].value in ("=>", "{"):
                            if toks[after].value == "=>":
                                end_idx = _js_expression_end(src, after + 1)
                            else:
                                close = src.close(after)
                                end_idx = close if close > after else after
                            parent = _enclosing_range(class_ranges, i)
                            qual = f"{parent}.{name}" if parent else name
                            kind = "method" if parent else "function"
                            sig_end = after if toks[after].value == "=>" else after - 1
                            add_symbol(name, qual, kind, i, end_idx, i, sig_end, parent)
                            i = max(end_idx + 1, i + 1)
                            continue
                elif k + 1 < n and toks[k].kind == "ident" and toks[k + 1].value == "=>":
                    end_idx = _js_expression_end(src, k + 2)
                    parent = _enclosing_range(class_ranges, i)
                    qual = f"{parent}.{name}" if parent else name
                    add_symbol(name, qual, "method" if parent else "function", i, end_idx, i, end_idx - 1, parent)
                    i = max(end_idx + 1, i + 1)
                    continue
        # Class method declaration at direct class-body depth.
        scope = _innermost_class(class_ranges, i)
        if scope is not None and _at_class_body_depth(src, scope[0], i):
            method_modifiers = {"static", "async", "get", "set", "public", "private", "protected",
                                "readonly", "abstract", "override"}
            m = i
            while m < n and toks[m].kind == "ident" and toks[m].value in method_modifiers:
                m += 1
            if (m < n and toks[m].kind == "ident" and toks[m].value not in _JS_METHOD_EXCLUDE
                    and toks[m].value not in method_modifiers
                    and m + 1 < n and toks[m + 1].value == "("):
                name_idx = m
                name = toks[name_idx].value
                # Method name followed by parameter list and body (or TS signature).
                pclose = src.close(name_idx + 1)
                if pclose > name_idx + 1:
                    after = pclose + 1
                    while after < n and toks[after].value not in ("{", ";", "="):
                        if toks[after].value == "(" and after in src.match:
                            after = src.match[after] + 1
                            continue
                        after += 1
                    if after < n and toks[after].value == "{":
                        close = src.close(after)
                        end_idx = close if close > after else after
                        parent = scope[2]
                        qual = f"{parent}.{name}" if parent else name
                        add_symbol(name, qual, "method", i, end_idx, i, after - 1, parent)
                        i = max(end_idx + 1, i + 1)
                        continue
        i += 1

    parsed.symbols = symbols
    parsed.imports = imports
    parsed.refs = _call_refs(src, symbols)
    return parsed


def _enclosing_range(ranges, index):
    """Innermost enclosing range for a monotonically advancing token index.

    Ranges are appended in source order as declarations are discovered, so
    finished trailing ranges can be dropped once and never rescanned. The
    reverse walk handles pre-collected ranges or a declaration header whose
    body opens after ``index``.
    """
    while ranges and ranges[-1][1] < index:
        ranges.pop()
    for start, end, qual in reversed(ranges):
        if start < index <= end:
            return qual
    return ""


def _innermost_class(ranges, index):
    while ranges and ranges[-1][1] < index:
        ranges.pop()
    if ranges:
        start, end, _ = ranges[-1]
        if start < index <= end:
            return ranges[-1]
    return None


def _at_class_body_depth(src: _Source, body_open: int, index: int) -> bool:
    """True when ``index`` is directly inside the class body, not a nested block."""
    if index <= body_open or index >= len(src.depth_before):
        return False
    return src.depth_before[index] == src.depth_before[body_open] + 1


def _skip_js_type_params(toks, start: int, n: int) -> int:
    """Return the index just after a balanced ``<...>`` type parameter list."""
    depth = 0
    j = start
    while j < n:
        value = toks[j].value
        if value == "<":
            depth += 1
        elif value == ">":
            depth -= 1
            if depth == 0:
                return j + 1
        elif value in (";", "{", "}"):
            return start
        j += 1
    return start


def _js_arrow_after_params(toks, pclose: int, n: int) -> int:
    """Find the top-level ``=>`` or body ``{`` after an arrow's parameter list."""
    after = pclose + 1
    if after >= n:
        return -1
    if toks[after].value != ":":
        return after
    j = after + 1
    depth = 0
    while j < n:
        value = toks[j].value
        if value in ("(", "[", "<"):
            depth += 1
        elif value in (")", "]", ">"):
            if depth > 0:
                depth -= 1
        elif depth == 0 and value in ("=>", "{", ";"):
            return j
        j += 1
    return -1


def _js_expression_end(src: _Source, start: int) -> int:
    toks = src.tokens
    n = len(toks)
    if start >= n:
        return max(0, n - 1)
    j = start
    if toks[j].value == "{":
        return src.close(j)
    depth = 0
    last = j
    while j < n:
        tok = toks[j]
        if tok.kind == "punct":
            if tok.value in "([{":
                depth += 1
            elif tok.value in ")]}":
                if depth == 0:
                    return max(last, j - 1)
                depth -= 1
            elif tok.value == ";" and depth == 0:
                return j
        if j > start and depth == 0 and tok.line > toks[last].line:
            return last
        last = j
        j += 1
    return n - 1


# ---------------------------------------------------------------------------
# Rust


def parse_rust(path: str, text: str) -> ParsedFile:
    parsed = ParsedFile(path=path, language="rust")
    src = _Source(path, text, "rust")
    toks = src.tokens
    n = len(toks)
    imports: list[dict] = []
    symbols: list[dict] = []
    impl_ranges: list[tuple[int, int, str]] = []

    def use_tree(start: int, prefix: list[str], stops: set[str], depth: int = 0) -> tuple[list[str], int]:
        """Expand a Rust use tree, including grouped `use a::{b, c}` imports."""
        modules: list[str] = []
        parts = list(prefix)
        if depth > 4:
            return modules, start
        j = start
        while j < n:
            tok = toks[j]
            value = tok.value
            if value in stops:
                if parts:
                    modules.append("::".join(parts))
                return modules, j
            if value == "{":
                close = src.close(j)
                if close <= j:
                    return modules, j + 1
                k = j + 1
                while k < close:
                    if toks[k].value == ",":
                        k += 1
                        continue
                    sub, k = use_tree(k, parts, {",", "}"}, depth + 1)
                    modules.extend(sub)
                    if k < close and toks[k].value == ",":
                        k += 1
                    elif k == j:
                        k += 1
                return modules, close + 1
            if value == "as":
                j += 2
                continue
            if tok.kind == "ident":
                if value != "self":
                    parts.append(value)
            j += 1
        if parts:
            modules.append("::".join(parts))
        return modules, j

    for i, tok in enumerate(toks):
        if tok.kind != "ident":
            continue
        if tok.value == "use":
            modules, _ = use_tree(i + 1, [], {";"})
            for module in modules:
                imports.append({"module": module, "level": 0, "names": []})
        elif tok.value == "mod" and i + 1 < n and toks[i + 1].kind == "ident":
            name = toks[i + 1].value
            if i + 2 < n and toks[i + 2].value == ";":
                imports.append({"module": name, "level": 0, "names": [], "kind": "mod"})
            else:
                j = src.next_of(i + 2, "{", 8)
                if j >= 0:
                    close = src.close(j)
                    end_idx = close if close > j else j
                    symbols.append(_symbol(name, name, "module", tok.line, toks[end_idx].line,
                                           f"mod {name}", "", ""))
                    if len(symbols) >= MAX_SYMBOLS_PER_FILE:
                        break
        elif tok.value == "impl":
            # impl<T> Type for Trait { ... } or impl Type { ... }
            j = i + 1
            if j < n and toks[j].value == "<":
                depth = 1
                j += 1
                while j < n and depth:
                    if toks[j].value == "<":
                        depth += 1
                    elif toks[j].value == ">":
                        depth -= 1
                    j += 1
            name_parts: list[str] = []
            seen_for = False
            while j < n and toks[j].value not in ("{", ";", "where"):
                if toks[j].value == "for":
                    seen_for = True
                    name_parts = []
                elif toks[j].kind == "ident":
                    name_parts.append(toks[j].value)
                j += 1
            if name_parts:
                type_name = "".join(name_parts)
                brace = src.next_of(j, "{", 120)
                if brace >= 0:
                    close = src.close(brace)
                    end_idx = close if close > brace else brace
                    impl_ranges.append((brace, end_idx, type_name))
        elif tok.value == "trait" and i + 1 < n and toks[i + 1].kind == "ident":
            name = toks[i + 1].value
            j = src.next_of(i + 2, "{", 40)
            if j >= 0:
                close = src.close(j)
                end_idx = close if close > j else j
                parent = _enclosing_range(impl_ranges, i)
                qual = f"{parent}::{name}" if parent else name
                symbols.append(_symbol(name, qual, "trait", tok.line, toks[end_idx].line,
                                       src.sig(i, j - 1), "", parent))
                impl_ranges.append((j, end_idx, qual))
        elif tok.value in ("struct", "enum", "union", "type", "const", "static") and i + 1 < n and toks[i + 1].kind == "ident":
            kind = "constant" if tok.value in ("const", "static") else tok.value
            name = toks[i + 1].value
            j = i + 2
            while j < n and toks[j].value not in (";", "{"):
                if toks[j].value == "=" and kind == "constant":
                    break
                j += 1
            end_idx = j
            if j < n and toks[j].value == "{":
                close = src.close(j)
                end_idx = close if close > j else j
            parent = _enclosing_range(impl_ranges, i)
            qual = f"{parent}::{name}" if parent else name
            if kind == "constant" and parent:
                qual = f"{parent}::{name}"
            symbols.append(_symbol(name, qual, kind, tok.line, toks[end_idx].line,
                                   src.sig(i, end_idx), "", parent))
            if kind in ("struct", "enum", "union") and j < n and toks[j].value == "{":
                # Named fields are not symbols, but struct body braces should not be treated as code scope.
                pass
        elif tok.value == "fn" and i + 1 < n and toks[i + 1].kind == "ident":
            name = toks[i + 1].value
            # Signature starts at preceding modifiers (pub, async, unsafe, const, extern).
            start = i
            k = i - 1
            while k >= 0 and toks[k].kind == "ident" and toks[k].value in _RUST_MODIFIERS:
                start = k
                k -= 1
            # Skip generics after name, then parameters.
            j = i + 2
            if j < n and toks[j].value == "<":
                depth = 1
                j += 1
                while j < n and depth:
                    if toks[j].value == "<":
                        depth += 1
                    elif toks[j].value == ">":
                        depth -= 1
                    j += 1
            if j < n and toks[j].value == "(":
                pclose = src.close(j)
                if pclose > j:
                    end_decl = pclose + 1
                    while end_decl < n and toks[end_decl].value not in ("{", ";"):
                        end_decl += 1
                    if end_decl < n and toks[end_decl].value == "{":
                        close = src.close(end_decl)
                        end_idx = close if close > end_decl else end_decl
                    else:
                        end_idx = max(pclose, end_decl - 1)
                    parent = _enclosing_range(impl_ranges, i)
                    qual = f"{parent}::{name}" if parent else name
                    symbols.append(_symbol(name, qual, "method" if parent else "function",
                                           toks[start].line, toks[end_idx].line,
                                           src.sig(start, end_decl - 1), "", parent))
        if len(symbols) >= MAX_SYMBOLS_PER_FILE:
            break

    parsed.symbols = symbols
    parsed.imports = imports
    parsed.refs = _call_refs(src, symbols)
    return parsed


# ---------------------------------------------------------------------------
# Go


def _go_type_end(src: _Source, name_idx: int, limit: int) -> int:
    """Return the last token index of one Go type declaration."""
    toks = src.tokens
    n = min(limit, len(toks))
    j = name_idx + 1
    if j < n and toks[j].value == "=":
        j += 1
    if j < n and toks[j].value in ("struct", "interface"):
        brace = -1
        if j + 1 < n and toks[j + 1].value == "{":
            brace = j + 1
        else:
            cand = src.next_of(j + 1, "{", 3)
            if 0 <= cand < n and toks[cand].line <= toks[j].line + 2:
                brace = cand
        if brace >= 0:
            close = src.close(brace)
            return close if close > brace else brace
    line = toks[name_idx].line
    while j + 1 < n and toks[j + 1].line == line and toks[j + 1].value not in (";", ")"):
        j += 1
    return j


def parse_go(path: str, text: str) -> ParsedFile:
    parsed = ParsedFile(path=path, language="go")
    src = _Source(path, text, "go")
    toks = src.tokens
    n = len(toks)
    imports: list[dict] = []
    symbols: list[dict] = []
    i = 0
    while i < n and len(symbols) < MAX_SYMBOLS_PER_FILE:
        tok = toks[i]
        if tok.kind != "ident":
            i += 1
            continue
        if tok.value == "import":
            j = i + 1
            if j < n and toks[j].value == "(":
                close = src.close(j)
                for k in range(j + 1, close if close > j else n):
                    if toks[k].kind == "string":
                        imports.append({"module": toks[k].value[1:-1], "level": 0, "names": []})
                i = (close if close > j else j) + 1
                continue
            if j < n and toks[j].kind == "string":
                imports.append({"module": toks[j].value[1:-1], "level": 0, "names": []})
                i = j + 1
                continue
        elif tok.value == "func":
            j = i + 1
            receiver = ""
            if j < n and toks[j].value == "(":
                rclose = src.close(j)
                if rclose > j:
                    names = [t.value for t in toks[j + 1:rclose] if t.kind == "ident"]
                    receiver = names[-1] if names else ""
                    j = rclose + 1
            if j < n and toks[j].kind == "ident":
                name = toks[j].value
                if j + 1 < n and toks[j + 1].value == "(":
                    pclose = src.close(j + 1)
                    if pclose > j + 1:
                        k = pclose + 1
                        while k < n and toks[k].value not in ("{", ";"):
                            k += 1
                        if k < n and toks[k].value == "{":
                            close = src.close(k)
                            end_idx = close if close > k else k
                        else:
                            end_idx = pclose
                        parent = receiver
                        qual = f"{parent}.{name}" if parent else name
                        symbols.append(_symbol(name, qual, "method" if parent else "function",
                                               tok.line, toks[end_idx].line,
                                               src.sig(i, k - 1 if k < n else end_idx), "", parent))
                        i = end_idx + 1
                        continue
        elif tok.value == "type":
            decls: list[tuple[int, int, int]] = []  # (name index, keyword index or -1, end index)
            if i + 1 < n and toks[i + 1].value == "(":
                close = src.close(i + 1)
                limit = close if close > i + 1 else n
                k = i + 2
                while k < limit:
                    if toks[k].kind == "ident" and (
                            k == i + 2 or toks[k - 1].value in ("}", ";")
                            or toks[k - 1].line < toks[k].line):
                        end_k = _go_type_end(src, k, limit)
                        decls.append((k, -1, end_k))
                        k = end_k + 1
                        continue
                    k += 1
                i = limit + 1
            elif i + 1 < n and toks[i + 1].kind == "ident":
                end_i = _go_type_end(src, i + 1, n)
                decls.append((i + 1, i, end_i))
                i = end_i + 1
            for name_idx, kw_idx, end_idx in decls:
                name = toks[name_idx].value
                start = kw_idx if kw_idx >= 0 else name_idx
                j = name_idx + 1
                if j < n and toks[j].value == "=":
                    j += 1
                kind = "type"
                brace = -1
                if j < n and toks[j].value in ("struct", "interface"):
                    kind = toks[j].value
                    if j + 1 < n and toks[j + 1].value == "{":
                        brace = j + 1
                    else:
                        cand = src.next_of(j + 1, "{", 3)
                        if cand >= 0 and toks[cand].line <= toks[j].line + 2:
                            brace = cand
                sig_end = brace - 1 if brace >= 0 else end_idx
                symbols.append(_symbol(name, name, kind, toks[name_idx].line, toks[end_idx].line,
                                       src.sig(start, max(start, sig_end)), "", ""))
            if decls:
                continue
        i += 1
    parsed.symbols = symbols
    parsed.imports = imports
    parsed.refs = _call_refs(src, symbols)
    return parsed


# ---------------------------------------------------------------------------
# C#, Java, C, C++


def parse_clike(path: str, text: str, language: str) -> ParsedFile:
    parsed = ParsedFile(path=path, language=language)
    src = _Source(path, text, language)
    toks = src.tokens
    n = len(toks)
    imports: list[dict] = []
    symbols: list[dict] = []
    type_ranges: list[tuple[int, int, str]] = []  # (body_open, body_close, qualname)
    active_types: list[tuple[int, int, str]] = []

    for i, tok in enumerate(toks):
        while active_types and active_types[-1][1] < i:
            active_types.pop()
        if tok.kind != "ident":
            continue
        if language == "csharp" and tok.value == "using" and i + 1 < n:
            j = i + 1
            parts = []
            while j < n and toks[j].value != ";":
                if toks[j].kind == "ident":
                    parts.append(toks[j].value)
                j += 1
            if parts and parts[0] != "static":
                imports.append({"module": ".".join(parts), "level": 0, "names": []})
        elif language == "java" and tok.value == "import" and i + 1 < n:
            j = i + 1
            parts = []
            while j < n and toks[j].value != ";":
                if toks[j].kind == "ident":
                    parts.append(toks[j].value)
                elif toks[j].value == "*":
                    parts.append("*")
                j += 1
            if parts:
                imports.append({"module": ".".join(parts), "level": 0, "names": []})
        elif tok.value == "include" and i > 0 and toks[i - 1].value == "#" and i + 1 < n:
            if toks[i + 1].kind == "string":
                imports.append({"module": toks[i + 1].value.strip("\"<>"), "level": 0, "names": []})
            elif toks[i + 1].value == "<":
                j = i + 2
                parts: list[str] = []
                while j < n and toks[j].value != ">" and toks[j].line == tok.line:
                    parts.append(toks[j].value)
                    j += 1
                if parts and j < n and toks[j].value == ">":
                    imports.append({"module": "".join(parts), "level": 0, "names": []})
        elif tok.value in ("class", "struct", "interface", "enum", "record") and i + 1 < n and toks[i + 1].kind == "ident":
            name = toks[i + 1].value
            j = i + 2
            while j < n and toks[j].value not in ("{", ";"):
                if toks[j].value == "(" and j in src.match:
                    j = src.match[j] + 1
                    continue
                j += 1
            if j < n and toks[j].value == "{":
                close = src.close(j)
                end_idx = close if close > j else j
                parent = (active_types[-1][2]
                          if active_types and active_types[-1][0] < i <= active_types[-1][1]
                          else "")
                qual = f"{parent}.{name}" if parent else name
                kind = {"class": "class", "struct": "struct", "interface": "interface",
                        "enum": "enum", "record": "class"}[tok.value]
                symbols.append(_symbol(name, qual, kind, tok.line, toks[end_idx].line,
                                       src.sig(i, j - 1), "", parent))
                entry = (j, end_idx, qual)
                type_ranges.append(entry)
                active_types.append(entry)
                if len(symbols) >= MAX_SYMBOLS_PER_FILE:
                    break
        elif tok.value == "namespace" and i + 1 < n and toks[i + 1].kind == "ident":
            parts = [toks[i + 1].value]
            j = i + 2
            while j < n and toks[j].value not in ("{", ";"):
                if toks[j].value == "." and j + 1 < n and toks[j + 1].kind == "ident":
                    parts.append(toks[j + 1].value)
                    j += 2
                    continue
                if toks[j].kind == "ident":
                    parts.append(toks[j].value)
                j += 1
            if j < n and toks[j].value == "{":
                name = ".".join(parts)
                close = src.close(j)
                end_idx = close if close > j else j
                parent = (active_types[-1][2]
                          if active_types and active_types[-1][0] < i <= active_types[-1][1]
                          else "")
                qual = f"{parent}.{name}" if parent else name
                symbols.append(_symbol(parts[-1], qual, "namespace", tok.line, toks[end_idx].line,
                                       f"namespace {name}", "", parent))
                entry = (j, end_idx, qual)
                type_ranges.append(entry)
                active_types.append(entry)

    # Methods and functions: declarations at member position in a type body
    # (or at file scope for C/C++ free functions). A bounded lookahead finds
    # the last identifier before the first parameter list, so generic return
    # types and modifiers are handled without a full grammar.
    i = 0
    modifiers = _CSHARP_MODIFIERS if language == "csharp" else _JAVA_MODIFIERS
    extra_modifiers = {"static", "inline", "constexpr", "extern", "template", "operator",
                       "virtual", "explicit", "friend", "const", "final", "native"}
    all_modifiers = modifiers | extra_modifiers
    type_cursor = 0
    active_types = []
    while i < n and len(symbols) < MAX_SYMBOLS_PER_FILE:
        while type_cursor < len(type_ranges) and type_ranges[type_cursor][0] < i:
            active_types.append(type_ranges[type_cursor])
            type_cursor += 1
        while active_types and active_types[-1][1] < i:
            active_types.pop()
        tok = toks[i]
        if tok.kind != "ident" or (tok.value in _CALL_KEYWORDS and tok.value not in all_modifiers):
            i += 1
            continue
        prev_tok = toks[i - 1] if i > 0 else None
        prev = prev_tok.value if prev_tok is not None else "{"
        at_line_start = prev_tok is None or prev_tok.line < tok.line
        if not (prev in ("{", "}", ";", "]") or tok.value in all_modifiers or at_line_start):
            i += 1
            continue
        scope = (active_types[-1]
                 if active_types and active_types[-1][0] < i <= active_types[-1][1]
                 else None)
        in_type = scope is not None and _at_class_body_depth(src, scope[0], i)
        # Inside a method body or at namespace level (not a type member): skip.
        if scope is not None and not in_type:
            i += 1
            continue
        if scope is None and language in ("csharp", "java"):
            i += 1
            continue
        # Look ahead for the parameter list before a terminator.
        k = i
        angle = 0
        paren = -1
        limit = min(n, i + 80)
        while k < limit:
            v = toks[k].value
            if v in (";", "{", "}", "=") and not (v == "=" and k + 1 < n and toks[k + 1].value == "=>"):
                break
            if v == "<":
                angle += 1
            elif v == ">":
                if angle:
                    angle -= 1
            elif v == "(" and angle == 0:
                paren = k
                break
            k += 1
        if paren <= i:
            i += 1
            continue
        name_idx = paren - 1
        if toks[name_idx].kind != "ident":
            i += 1
            continue
        name = toks[name_idx].value
        if name in _CALL_KEYWORDS or name in all_modifiers:
            i += 1
            continue
        pclose = src.close(paren)
        if pclose <= paren:
            i += 1
            continue
        after = pclose + 1
        while after < n and toks[after].value not in ("{", ";", "=>"):
            if toks[after].value == "(" and after in src.match:
                after = src.match[after] + 1
                continue
            if toks[after].value in ("}",):
                break
            after += 1
        if after >= n or toks[after].value == "}":
            i += 1
            continue
        if in_type:
            parent = scope[2]
            qual = f"{parent}.{name}"
            kind = "method"
        else:
            # C/C++ free function: needs a return type before the name.
            if name_idx <= i:
                i += 1
                continue
            parent = ""
            qual = name
            kind = "function"
        if toks[after].value == "{":
            close = src.close(after)
            end_idx = close if close > after else after
        elif toks[after].value == "=>":
            end_idx = after + 1
            while end_idx < n and toks[end_idx].value != ";":
                end_idx += 1
        else:
            end_idx = after
        symbols.append(_symbol(name, qual, kind, toks[i].line, toks[end_idx].line,
                               src.sig(i, after - 1), "", parent))
        i = end_idx + 1

    parsed.symbols = symbols
    parsed.imports = imports
    parsed.refs = _call_refs(src, symbols)
    return parsed


# ---------------------------------------------------------------------------
# Markdown headings


def parse_markdown(path: str, text: str) -> ParsedFile:
    parsed = ParsedFile(path=path, language="markdown")
    in_fence = False
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if stripped.startswith("#"):
            level = len(stripped) - len(stripped.lstrip("#"))
            title = stripped[level:].strip()
            if 1 <= level <= 6 and title:
                parsed.symbols.append(_symbol(title, title, "heading", lineno, lineno,
                                              f"{'#' * level} {title}", "", ""))
                if len(parsed.symbols) >= MAX_SYMBOLS_PER_FILE:
                    break
    return parsed


def parse_text(path: str, language: str | None, text: str) -> ParsedFile:
    if language == "python":
        return parse_python(path, text)
    if language in ("javascript", "typescript"):
        return parse_js(path, text, language)
    if language == "rust":
        return parse_rust(path, text)
    if language == "go":
        return parse_go(path, text)
    if language in ("csharp", "java", "c", "cpp"):
        return parse_clike(path, text, language)
    if language == "markdown":
        return parse_markdown(path, text)
    return ParsedFile(path=path, language=language or "text")
