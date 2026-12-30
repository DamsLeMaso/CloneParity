"""Hybrid code retrieval, ranking, token budgets and progressive context.

Signals: BM25 over weighted file text, symbol-name matches, path matches and
dependency-graph proximity. Two fusion modes are implemented: score-weighted
Reciprocal Rank Fusion (RRF, default; measured best on the independent
real-project benchmark) and normalized weighted score. Every response is bounded by a configurable
token budget estimated as ceil(chars/4), and repeated code blocks can be
deduplicated across calls through a small session ledger.
"""
from __future__ import annotations

import contextlib
import contextvars
import functools
import hashlib
import math
import re
import threading
import time
from collections import Counter

from .engine import UsageError
from .codeparse import normalize_language
from .codeindex import CodeIndex, build_index, recent_changes

TOKEN_ESTIMATOR = "ceil(chars/4)"
DEFAULT_BUDGET = 2000
MIN_BUDGET = 64
MAX_BUDGET = 200000
DEFAULT_LIMIT = 10
MAX_LIMIT = 100
DEFAULT_DEPTH = 2
MAX_MAP_FILES = 2000

_CURRENT_LEDGER: contextvars.ContextVar["ContextLedger | None"] = contextvars.ContextVar(
    "cloneparity_context_ledger", default=None)


def current_ledger() -> "ContextLedger | None":
    """Return the active session ledger (set by the MCP server or a caller)."""
    return _CURRENT_LEDGER.get()


def bind_ledger(ledger: "ContextLedger | None"):
    """Bind a ledger to the current context and return the reset token."""
    return _CURRENT_LEDGER.set(ledger)


@contextlib.contextmanager
def use_ledger(ledger: "ContextLedger | None"):
    """Bind a ledger to the current context for repeated tool calls."""
    token = bind_ledger(ledger)
    try:
        yield ledger
    finally:
        _CURRENT_LEDGER.reset(token)

STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "where", "when",
    "what", "how", "are", "was", "were", "has", "have", "had", "not", "but", "you",
    "your", "our", "its", "can", "will", "should", "would", "could", "about", "then",
    "than", "there", "their", "them", "they", "use", "used", "using", "via", "per",
    "def", "class", "return", "import", "function", "const", "let", "var", "pub",
    "fn", "func", "self", "this", "true", "false", "none", "null", "nil", "else",
    "elif", "while", "switch", "case", "break", "continue", "pass", "new", "public",
    "private", "static", "async", "await", "try", "except", "catch", "throw",
}

_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]+")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_FILTER_RE = re.compile(r"^(lang|language|kind|path):(.+)$", re.I)
_SNIPPET_LINES = 24
# Encoded symbol posting weight table. A posting entry is (symbol_index << 3)
# | code where bits select name (+3), qualified name (+1) and signature/doc
# (+0.4) membership.
_SYM_WEIGHTS = (0.0, 0.4, 1.0, 1.4, 3.0, 3.4, 4.0, 4.4)


def estimate_tokens(text: str) -> int:
    """Portable token estimate used for budgets; deterministic across platforms."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def tokenize_code(text: str) -> list[str]:
    tokens: list[str] = []
    for match in _WORD_RE.finditer(text):
        word = match.group(0)
        for part in _CAMEL_RE.split(word):
            for piece in part.split("_"):
                piece = piece.lower()
                if len(piece) >= 2 and piece not in STOPWORDS:
                    tokens.append(piece)
    return tokens


@functools.lru_cache(maxsize=65536)
def _tokenize_cached(text: str) -> tuple[str, ...]:
    """Immutable tokenization result for repeated names/signatures/paths."""
    return tuple(tokenize_code(text))


def _path_tokens(path: str) -> tuple[str, ...]:
    return _tokenize_cached(path)


class _Budget:
    def __init__(self, limit: int):
        self.limit = limit
        self.text = ""
        self.tokens = 0
        self.truncated = False

    def try_add(self, block: str) -> bool:
        candidate = block if not self.text else self.text + "\n" + block
        tokens = estimate_tokens(candidate)
        if tokens > self.limit:
            self.truncated = True
            return False
        self.text = candidate
        self.tokens = tokens
        return True

    def remaining(self) -> int:
        return max(0, self.limit - self.tokens)

    def add_if_fits(self, block: str) -> bool:
        """Add an optional section only when it fits, without truncating."""
        candidate = block if not self.text else self.text + "\n" + block
        tokens = estimate_tokens(candidate)
        if tokens > self.limit:
            return False
        self.text = candidate
        self.tokens = tokens
        return True


class ContextLedger:
    """Content-hash ledger preventing the same code block from being resent."""

    def __init__(self, max_entries: int = 4000):
        self._seen: dict[str, str] = {}
        self._order: list[str] = []
        self._max = max_entries
        self._lock = threading.Lock()
        self.deduped = 0
        self.tokens_saved = 0
        self._calls = 0
        self._queries: list[dict] = []
        self._files: dict[str, int] = {}

    def lookup(self, block: str) -> str | None:
        key = hashlib.sha256(block.encode("utf-8", "replace")).hexdigest()[:20]
        with self._lock:
            return self._seen.get(key)

    def remember(self, block: str, label: str) -> None:
        key = hashlib.sha256(block.encode("utf-8", "replace")).hexdigest()[:20]
        with self._lock:
            if key in self._seen:
                return
            if len(self._order) >= self._max:
                old = self._order.pop(0)
                self._seen.pop(old, None)
            self._seen[key] = label
            self._order.append(key)

    def record_dedupe(self, tokens_saved: int) -> None:
        with self._lock:
            self.deduped += 1
            self.tokens_saved += max(0, tokens_saved)

    def record_call(self, tool: str, query: str, paths: list[str] | None = None) -> None:
        with self._lock:
            self._calls += 1
            self._queries.append({"tool": tool, "query": _clip_line(query or "", 120),
                                  "paths": list(dict.fromkeys(paths or []))[:20]})
            if len(self._queries) > 50:
                self._queries.pop(0)
            for path in paths or []:
                self._files[path] = self._files.get(path, 0) + 1

    def session_summary(self) -> dict:
        with self._lock:
            recent_files = list(self._files)[-30:]
            return {
                "calls": self._calls,
                "queries": list(self._queries[-5:]),
                "files": recent_files,
                "deduped": self.deduped,
                "tokens_saved": self.tokens_saved,
            }

    def snapshot(self) -> dict:
        with self._lock:
            return {"deduped": self.deduped, "tokens_saved": self.tokens_saved}


def _valid_budget(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise UsageError("budget must be an integer token count")
    if value < MIN_BUDGET or value > MAX_BUDGET:
        raise UsageError(f"budget must be between {MIN_BUDGET} and {MAX_BUDGET} tokens")
    return value


def _valid_limit(value, name: str = "limit", maximum: int = MAX_LIMIT) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise UsageError(f"{name} must be an integer")
    if value < 1 or value > maximum:
        raise UsageError(f"{name} must be between 1 and {maximum}")
    return value


def _clip_line(text: str, limit: int = 160) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _parse_query(query: str) -> tuple[list[str], list[str], dict]:
    filters = {"language": None, "kind": None, "path": None}
    words: list[str] = []
    for raw in (query or "").split():
        match = _FILTER_RE.match(raw)
        if match:
            key = match.group(1).lower()
            value = match.group(2)
            if key in ("lang", "language"):
                filters["language"] = normalize_language(value)
            elif key == "kind":
                filters["kind"] = value.lower()
            else:
                filters["path"] = value
        else:
            words.append(raw)
    return tokenize_code(" ".join(words)), words, filters


class Retriever:
    def __init__(self, index: CodeIndex, *, k1: float = 1.2, b: float = 0.75):
        self.index = index
        self.k1 = k1
        self.b = b
        self.paths = sorted(index.files)
        self.path_index = {path: i for i, path in enumerate(self.paths)}
        self.path_tokens = {path: _path_tokens(path) for path in self.paths}
        self._recent_cache: tuple[float, int, dict] | None = None
        self._build_path_index()
        self._build_symbol_index()
        self._build_bm25()

    def _build_path_index(self) -> None:
        self.path_exact: dict[str, set[str]] = {}
        self.path_trigram: dict[str, set[str]] = {}
        for path in self.paths:
            for token in set(self.path_tokens.get(path) or ()):
                self.path_exact.setdefault(token, set()).add(path)
                if len(token) >= 3:
                    self.path_trigram.setdefault(token[:3], set()).add(path)

    # -- index construction -------------------------------------------------
    def _build_bm25(self) -> None:
        self.term_postings: dict[str, dict[str, int]] = {}
        self.doc_len: dict[str, int] = {}
        self.df: Counter = Counter()
        name_tokens_list = self._sym_name_tokens_list
        qual_tokens_list = self._sym_qual_tokens_list
        sig_tokens_list = self._sym_sig_tokens_list
        symbols = self.index.symbols
        sym_pos = 0
        for path in self.paths:
            record = self.index.files[path]
            text = self.index.texts.get(path, "")
            counts: Counter = Counter(_tokenize_cached(text))
            # Path, symbol signatures/docs and names are weighted fields in one
            # BM25 model. Reusing the per-symbol token lists built for the
            # symbol index avoids tokenizing every name/signature twice.
            for token in self.path_tokens.get(path) or ():
                counts[token] += 3
            while sym_pos < len(symbols) and symbols[sym_pos]["path"] == path:
                for token in name_tokens_list[sym_pos]:
                    counts[token] += 3
                for token in qual_tokens_list[sym_pos]:
                    counts[token] += 3
                for token in sig_tokens_list[sym_pos]:
                    counts[token] += 1
                sym_pos += 1
            self.doc_len[path] = sum(counts.values())
            for term, count in counts.items():
                self.term_postings.setdefault(term, {})[path] = count
                self.df[term] += 1
        # Per-symbol token lists are only needed while building BM25 postings.
        del self._sym_name_tokens_list, self._sym_qual_tokens_list, self._sym_sig_tokens_list
        self.n_docs = max(1, len(self.paths))
        self.avgdl = (sum(self.doc_len.values()) / self.n_docs) if self.paths else 1.0
        self.idf = {term: math.log(1.0 + (self.n_docs - df + 0.5) / (df + 0.5))
                    for term, df in self.df.items()}

    def _build_symbol_index(self) -> None:
        self.sym_postings: dict[str, list[int]] = {}
        self.sym_lower_names: list[str] = []
        self.sym_lower_quals: list[str] = []
        self.sym_by_lower_name: dict[str, list[int]] = {}
        self.sym_by_lower_qual: dict[str, list[int]] = {}
        path_index = self.path_index
        self._sym_path_ids: list[int] = []
        self._sym_kinds: list[str] = []
        name_tokens_list: list[list[str]] = []
        qual_tokens_list: list[list[str]] = []
        sig_tokens_list: list[list[str]] = []
        postings = self.sym_postings
        for idx, symbol in enumerate(self.index.symbols):
            name_tokens = _tokenize_cached(symbol["name"])
            qual_tokens = _tokenize_cached(symbol["qualname"])
            sig_tokens = _tokenize_cached(symbol["signature"] + " " + symbol["doc"])
            name_tokens_list.append(name_tokens)
            qual_tokens_list.append(qual_tokens)
            sig_tokens_list.append(sig_tokens)
            name_set = set(name_tokens)
            qual_set = set(qual_tokens)
            sig_set = set(sig_tokens)
            name_lower = symbol["name"].lower()
            qual_lower = symbol["qualname"].lower()
            self.sym_lower_names.append(name_lower)
            self.sym_lower_quals.append(qual_lower)
            self._sym_path_ids.append(path_index[symbol["path"]])
            self._sym_kinds.append(symbol["kind"])
            self.sym_by_lower_name.setdefault(name_lower, []).append(idx)
            self.sym_by_lower_qual.setdefault(qual_lower, []).append(idx)
            encoded_index = idx << 3
            for term in name_set | qual_set | sig_set:
                code = ((4 if term in name_set else 0)
                        | (2 if term in qual_set else 0)
                        | (1 if term in sig_set else 0))
                postings.setdefault(term, []).append(encoded_index | code)
        self._sym_name_tokens_list = name_tokens_list
        self._sym_qual_tokens_list = qual_tokens_list
        self._sym_sig_tokens_list = sig_tokens_list

    def _recent(self, limit: int) -> dict:
        """Bounded recent Git metadata, cached briefly per retriever snapshot."""
        now = time.monotonic()
        cached = self._recent_cache
        if cached is not None and cached[1] == limit and now - cached[0] < 2.0:
            return cached[2]
        value = recent_changes(self.index.root, limit, set(self.index.files))
        self._recent_cache = (now, limit, value)
        return value

    def invalidate(self) -> None:
        """Rebuild derived search structures from the current index."""
        self.paths = sorted(self.index.files)
        self.path_index = {path: i for i, path in enumerate(self.paths)}
        self.path_tokens = {path: _path_tokens(path) for path in self.paths}
        self._recent_cache = None
        self._build_path_index()
        self._build_symbol_index()
        self._build_bm25()

    # -- signals ------------------------------------------------------------
    def _bm25_scores(self, terms: list[str]) -> dict[str, float]:
        # Dense float arrays indexed by path id avoid repeated string hashing
        # for common terms that match tens of thousands of files.
        n_paths = len(self.paths)
        path_index = self.path_index
        doc_len = self.doc_len
        avgdl = self.avgdl
        k1 = self.k1
        k1_plus_1 = k1 + 1.0
        b = self.b
        one_minus_b = 1.0 - b
        idf_map = self.idf
        postings_map = self.term_postings
        values = [0.0] * n_paths
        touched: list[int] = []
        # Stable term order keeps floating-point accumulation reproducible.
        for term in dict.fromkeys(terms):
            idf = idf_map.get(term)
            if idf is None:
                continue
            postings = postings_map.get(term)
            if not postings:
                continue
            for path, tf in postings.items():
                pid = path_index[path]
                if values[pid] == 0.0:
                    touched.append(pid)
                dl = doc_len[path]
                denom = tf + k1 * (one_minus_b + b * dl / avgdl)
                values[pid] += idf * (tf * k1_plus_1 / denom)
        paths = self.paths
        return {paths[pid]: values[pid] for pid in touched}

    def _symbol_scores(self, terms: list[str], query_original: str,
                       kind: str | None = None) -> tuple[dict[str, float], dict[int, float]]:
        """Score symbols by token postings and aggregate them per file.

        Returns file scores and a compact ``{symbol_index: score}`` map; matched
        symbols for the handful of returned hits are materialized later instead
        of building per-symbol tuples for every candidate file.
        """
        term_set = set(terms)
        symbols = self.index.symbols
        raw_values = [0.0] * len(symbols)
        touched: list[int] = []
        weights = _SYM_WEIGHTS
        for term in sorted(term_set):
            postings = self.sym_postings.get(term)
            if not postings:
                continue
            for entry in postings:
                idx = entry >> 3
                if raw_values[idx] == 0.0:
                    touched.append(idx)
                raw_values[idx] += weights[entry & 7]
        lowered = query_original.strip().lower()
        # Exact and substring identifier matches use the original query text,
        # not the snake/camel-split tokens (so `compute_total` still gets the
        # exact-name bonus).
        bonus: dict[int, float] = {}
        if lowered and " " not in lowered:
            exact_names = self.sym_by_lower_name.get(lowered)
            if exact_names:
                for idx in exact_names:
                    if raw_values[idx] == 0.0 and idx not in bonus:
                        touched.append(idx)
                    bonus[idx] = 12.0
            exact_quals = self.sym_by_lower_qual.get(lowered)
            if exact_quals:
                for idx in exact_quals:
                    if raw_values[idx] == 0.0 and idx not in bonus:
                        touched.append(idx)
                    if 12.0 > bonus.get(idx, 0.0):
                        bonus[idx] = 12.0
            # Only names receive the partial-identifier bonus; scanning the
            # name keys (not the larger qualified-name set) discovers partial
            # matches that tokenization alone cannot find.
            for name_lower, indices in self.sym_by_lower_name.items():
                if name_lower != lowered and lowered in name_lower:
                    for idx in indices:
                        if raw_values[idx] == 0.0 and idx not in bonus:
                            touched.append(idx)
                        if 2.5 > bonus.get(idx, 0.0):
                            bonus[idx] = 2.5
        # Aggregate per path while scanning touched symbols once: only top and
        # the sum of the rest are needed for diminishing-returns file scoring.
        n_paths = len(self.paths)
        top_by_path = [0.0] * n_paths
        rest_by_path = [0.0] * n_paths
        touched_paths: list[int] = []
        path_ids = self._sym_path_ids
        kinds = self._sym_kinds
        bonus_get = bonus.get
        final_scores: dict[int, float] = {}
        for idx in touched:
            symbol_kind = kinds[idx]
            if kind and symbol_kind != kind:
                continue
            score = raw_values[idx] + bonus_get(idx, 0.0)
            if score <= 0:
                continue
            # Prefer definitions over headings/docs when scores tie.
            if symbol_kind == "heading":
                score *= 0.4
            final_scores[idx] = score
            pid = path_ids[idx]
            top = top_by_path[pid]
            if top == 0.0:
                top_by_path[pid] = score
                touched_paths.append(pid)
            elif score > top:
                rest_by_path[pid] += top
                top_by_path[pid] = score
            else:
                rest_by_path[pid] += score
        paths = self.paths
        scores: dict[str, float] = {}
        for pid in touched_paths:
            top = top_by_path[pid]
            rest = rest_by_path[pid]
            scores[paths[pid]] = top + min(0.5 * top, 0.25 * rest)
        return scores, final_scores

    def _matched_symbols(self, symbol_scores: dict[int, float],
                         paths: set[str]) -> dict[str, list[tuple[float, dict]]]:
        """Collect matched symbols only for the requested result paths."""
        matched: dict[str, list[tuple[float, dict]]] = {}
        symbols = self.index.symbols
        for idx, score in symbol_scores.items():
            symbol = symbols[idx]
            path = symbol["path"]
            if path in paths:
                matched.setdefault(path, []).append((score, symbol))
        return matched

    def _path_scores(self, terms: list[str], path_filter: str | None = None) -> dict[str, float]:
        counts: dict[str, float] = {}
        term_set = set(terms)
        for term in term_set:
            exact = self.path_exact.get(term, ())
            for path in exact:
                counts[path] = counts.get(path, 0.0) + 1.0
            if len(term) >= 3:
                exact_set = exact if isinstance(exact, set) else set(exact)
                for path in self.path_trigram.get(term[:3], ()):
                    if path in exact_set:
                        continue
                    tokens = self.path_tokens.get(path) or ()
                    if any(tok.startswith(term) for tok in tokens):
                        counts[path] = counts.get(path, 0.0) + 0.5
        scores: dict[str, float] = {}
        for path, count in counts.items():
            if path_filter and not path.startswith(path_filter):
                continue
            tokens = self.path_tokens.get(path) or ()
            if not tokens:
                continue
            # Shorter, focused paths get a small bonus.
            scores[path] = count * (1.0 + 1.0 / (1.0 + len(tokens) / 8.0))
        return scores

    def _graph_scores(self, base: dict[str, float], depth: int = DEFAULT_DEPTH,
                      allowed: set[str] | None = None) -> dict[str, float]:
        if not base:
            return {}
        seeds = sorted(base.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        max_seed = max((v for _, v in seeds), default=1.0) or 1.0
        graph: dict[str, float] = {}
        frontier: dict[str, float] = {}
        for path, score in seeds:
            frontier[path] = score / max_seed
        for hop in range(depth):
            decay = 0.38 if hop == 0 else 0.32
            nxt: dict[str, float] = {}
            for source, value in frontier.items():
                for target, weight in self.index.edges.get(source, {}).items():
                    if target in frontier or (allowed is not None and target not in allowed):
                        continue
                    contribution = value * decay * min(1.0, 0.6 + 0.2 * weight)
                    nxt[target] = max(nxt.get(target, 0.0), contribution)
                # Reverse dependents are relevant context too, with lower weight.
                for target in self.index.reverse_edges.get(source, ()):
                    if target in frontier or (allowed is not None and target not in allowed):
                        continue
                    contribution = value * decay * 0.5
                    nxt[target] = max(nxt.get(target, 0.0), contribution)
            for target, value in nxt.items():
                graph[target] = max(graph.get(target, 0.0), value)
            frontier = nxt
            if not frontier:
                break
        return graph

    @staticmethod
    def _normalize(scores: dict[str, float]) -> dict[str, float]:
        if not scores:
            return {}
        top = max(scores.values())
        if top <= 0:
            return {}
        return {key: value / top for key, value in scores.items()}

    def _exact_definition_boost(self, query: str, allowed: set[str] | None,
                                kind: str | None = None) -> dict[str, float]:
        """Small fusion bonus for files declaring an exact identifier query.

        Without it, a large test/helper file with many symbols merely
        containing the term can outrank the single exact declaration.
        """
        lowered = query.lower()
        declaration_kinds = {"function", "class", "struct", "interface", "trait",
                             "enum", "type", "namespace", "module", "const", "variable"}
        boost: dict[str, float] = {}
        candidates = list(self.index.by_lower.get(lowered, []))
        candidates.extend(self.index.by_qual_lower.get(lowered, []))
        for symbol in candidates:
            path = symbol["path"]
            if allowed is not None and path not in allowed:
                continue
            if kind and symbol["kind"] != kind:
                continue
            if symbol["kind"] == "heading":
                continue
            top_level = "." not in symbol["qualname"] and symbol["kind"] in declaration_kinds
            strength = 0.25 if top_level else 0.15
            if strength > boost.get(path, 0.0):
                boost[path] = strength
        return boost

    def rank(self, query: str, *, limit: int = DEFAULT_LIMIT, language: str | None = None,
             kind: str | None = None, path_prefix: str | None = None,
             fusion: str = "rrf", boost_paths: dict[str, float] | None = None,
             depth: int = DEFAULT_DEPTH) -> dict:
        if fusion not in ("weighted", "rrf"):
            raise UsageError("fusion must be 'weighted' or 'rrf'")
        terms, raw_words, filters = _parse_query(query)
        language = normalize_language(language) or filters["language"]
        kind = (kind or filters["kind"] or "").lower() or None
        path_prefix = path_prefix or filters["path"]
        allowed: set[str] | None = None
        if language:
            allowed = {p for p in self.paths if self.index.files[p]["language"] == language}
        if path_prefix:
            allowed = {p for p in (allowed if allowed is not None else self.paths)
                       if p.startswith(path_prefix)}
        if not terms:
            # Filter-only query: rank by graph importance and symbol counts.
            base = {p: self._importance(p) for p in (allowed if allowed is not None else self.paths)}
            ranked = sorted(base.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
            return {"terms": [], "filters": {"language": language, "kind": kind, "path": path_prefix},
                    "fusion": fusion, "hits": [{"path": p, "score": s, "parts": {"importance": s},
                                                "matched_symbols": self.index.file_symbols(p)[:5]}
                                               for p, s in ranked],
                    "counts": {"files": len(self.paths)}}
        bm25 = self._bm25_scores(terms)
        if allowed is not None:
            bm25 = {p: s for p, s in bm25.items() if p in allowed}
        symbol_scores, symbol_scores_by_idx = self._symbol_scores(terms, " ".join(raw_words), kind)
        if allowed is not None:
            symbol_scores = {p: s for p, s in symbol_scores.items() if p in allowed}
        path_scores = self._path_scores(terms, path_prefix)
        if allowed is not None:
            path_scores = {p: s for p, s in path_scores.items() if p in allowed}
        bm25_n = self._normalize(bm25)
        sym_n = self._normalize(symbol_scores)
        path_n = self._normalize(path_scores)
        exact_boost: dict[str, float] = {}
        if len(raw_words) == 1 and raw_words[0] and " " not in raw_words[0]:
            exact_boost = self._exact_definition_boost(raw_words[0], allowed, kind)
        base: dict[str, float] = {}
        for path in set(bm25_n) | set(sym_n) | set(path_n):
            base[path] = 0.58 * bm25_n.get(path, 0.0) + 0.27 * sym_n.get(path, 0.0) + 0.15 * path_n.get(path, 0.0)
        graph = self._graph_scores(base, depth, allowed)
        graph_n = self._normalize(graph)
        boost = boost_paths or {}
        candidates: dict[str, tuple[float, dict | None]] = {}
        if fusion == "weighted":
            for path in set(base) | set(graph_n) | set(boost):
                if allowed is not None and path not in allowed:
                    continue
                score = (0.50 * bm25_n.get(path, 0.0) + 0.25 * sym_n.get(path, 0.0)
                         + 0.10 * path_n.get(path, 0.0) + 0.15 * graph_n.get(path, 0.0))
                extra: dict | None = None
                if path in exact_boost:
                    score += exact_boost[path]
                    extra = {"exact": exact_boost[path]}
                if path in boost:
                    focus = min(1.0, max(0.0, boost[path]))
                    score += 0.25 * focus
                    if extra is None:
                        extra = {"focus": focus}
                    else:
                        extra["focus"] = focus
                if score > 0:
                    candidates[path] = (score, extra)
        else:
            k = 60.0
            lists = [
                (1.0, sorted(bm25_n.items(), key=lambda kv: (-kv[1], kv[0]))),
                (0.8, sorted(sym_n.items(), key=lambda kv: (-kv[1], kv[0]))),
                (0.35, sorted(path_n.items(), key=lambda kv: (-kv[1], kv[0]))),
                (0.5, sorted(graph_n.items(), key=lambda kv: (-kv[1], kv[0]))),
            ]
            rrf: dict[str, float] = {}
            for weight, ranked in lists:
                for rank, (path, value) in enumerate(ranked, 1):
                    # Score-weighted RRF: rank order fuses signals while the
                    # normalized strength prevents a weak noisy list (common
                    # path tokens, distant graph neighbours) from outvoting a
                    # dominant BM25/symbol match.
                    rrf[path] = rrf.get(path, 0.0) + weight * value / (k + rank)
            for path, value in boost.items():
                if allowed is None or path in allowed:
                    rrf[path] = rrf.get(path, 0.0) + 0.25 * value / (k + 1)
            top_raw = max(rrf.values()) if rrf else 0.0
            if top_raw > 0:
                for path, strength in exact_boost.items():
                    rrf[path] = rrf.get(path, 0.0) + strength * top_raw
            top = max(rrf.values()) if rrf else 1.0
            candidates = {path: (value / top, None) for path, value in rrf.items()}
        if kind:
            # Keep files that define a symbol of the requested kind. Files can
            # match BM25 through another kind (for example a class) while still
            # defining the requested function, so fall back to all file symbols.
            candidates = {
                path: entry for path, entry in candidates.items()
                if path in symbol_scores
                or any(s["kind"] == kind for s in self.index.by_path.get(path, ()))
            }
        ordered = sorted(candidates.items(), key=lambda kv: (-kv[1][0], kv[0]))
        top_items = ordered[:limit]
        # Build response payloads and matched symbols only for the returned
        # hits, not for every candidate file (common terms can match thousands).
        matched = self._matched_symbols(symbol_scores_by_idx, {path for path, _ in top_items})
        hits: list[dict] = []
        for path, (score, extra) in top_items:
            parts = {"bm25": bm25_n.get(path, 0.0), "symbol": sym_n.get(path, 0.0),
                     "path": path_n.get(path, 0.0), "graph": graph_n.get(path, 0.0)}
            if extra:
                parts.update(extra)
            items = matched.get(path)
            if items:
                ordered_symbols = sorted(items, key=lambda pair: (
                    -pair[0], pair[1]["line"], pair[1]["qualname"]))[:8]
                symbols = [pair[1] for pair in ordered_symbols]
            else:
                symbols = []
            if kind:
                matching = [s for s in symbols if s["kind"] == kind]
                if not matching:
                    matching = [s for s in self.index.file_symbols(path) if s["kind"] == kind][:8]
                symbols = matching
            hits.append({"path": path, "score": score, "parts": parts,
                         "matched_symbols": symbols})
        return {"terms": terms, "filters": {"language": language, "kind": kind, "path": path_prefix},
                "fusion": fusion, "hits": hits, "total_candidates": len(candidates),
                "counts": {"files": len(self.paths)}}

    def _importance(self, path: str) -> float:
        record = self.index.files[path]
        out_degree = sum(self.index.edges.get(path, {}).values())
        in_degree = len(self.index.dependents(path))
        return (2.0 * in_degree + 0.8 * out_degree + 0.25 * len(record["symbols"])
                + math.log1p(record["size"] / 500.0))

    # -- rendering helpers --------------------------------------------------
    @staticmethod
    def _symbol_line(symbol: dict, max_len: int = 140) -> str:
        signature = symbol.get("signature") or symbol["name"]
        return f"  {symbol['kind']} {_clip_line(signature, max_len)} [L{symbol['line']}]"

    def _file_block(self, path: str, hit: dict, detail: str, budget: _Budget,
                    ledger: ContextLedger | None, local_seen: set[str],
                    dedupe: bool) -> tuple[str | None, dict, int, int]:
        """Render one result item; returns (text_block, data, deduped_items, dedupe_tokens_saved)."""
        record = self.index.files[path]
        symbols = hit.get("matched_symbols") or []
        score = hit.get("score", 0.0)
        data: dict = {"path": path, "score": round(score, 4),
                      "parts": {k: round(v, 4) for k, v in hit.get("parts", {}).items()},
                      "language": record["language"],
                      "matched_symbols": [{"name": s["name"], "qualname": s["qualname"],
                                           "kind": s["kind"], "line": s["line"],
                                           "end_line": s["end_line"], "signature": s["signature"]}
                                          for s in symbols[:8]]}
        lines: list[str] = [f"{path} (score {score:.3f})"]
        if detail in ("signature", "snippet", "code") and symbols:
            for symbol in symbols[:5]:
                lines.append(self._symbol_line(symbol))
        elif detail == "summary" and symbols:
            lines.append("  symbols: " + ", ".join(s["qualname"] for s in symbols[:6]))
        deduped = 0
        saved_tokens = 0
        if detail in ("snippet", "code"):
            text = self.index.texts.get(path, "")
            if detail == "code":
                block = text
                label = f"{path} (full file)"
            else:
                block = self._best_snippet(text, hit.get("terms") or [])
                label = f"{path}:snippet"
            if block:
                digest = hashlib.sha256(block.encode("utf-8", "replace")).hexdigest()[:20]
                already = None
                if dedupe and digest in local_seen:
                    already = "current response"
                elif dedupe and ledger is not None:
                    already = ledger.lookup(block)
                if already:
                    marker = f"  [already sent: {label}]"
                    if budget.try_add("\n".join(lines) + "\n" + marker):
                        data["deduped"] = True
                        deduped += 1
                        saved_tokens += max(0, estimate_tokens(block) - estimate_tokens(marker))
                        if ledger is not None:
                            ledger.record_dedupe(max(0, estimate_tokens(block) - estimate_tokens(marker)))
                        return "\n".join(lines) + "\n" + marker, data, deduped, saved_tokens
                    return None, data, deduped, saved_tokens
                candidate = "\n".join(lines) + "\n```" + ("\n" + block if block else "") + "\n```"
                if not budget.try_add(candidate):
                    # Fall back to header + signatures without code.
                    fallback = "\n".join(lines)
                    if budget.try_add(fallback):
                        data["truncated_code"] = True
                        return fallback, data, 0, 0
                    return None, data, 0, 0
                if detail == "code":
                    data["code"] = block
                else:
                    data["snippet"] = block
                local_seen.add(digest)
                if ledger is not None:
                    ledger.remember(block, label)
                return candidate, data, 0, 0
        block_text = "\n".join(lines)
        if not budget.try_add(block_text):
            return None, data, 0, 0
        return block_text, data, 0, 0

    def _best_snippet(self, text: str, terms: list[str], max_lines: int = _SNIPPET_LINES) -> str:
        lines = text.splitlines()
        if not lines:
            return ""
        if not terms:
            return "\n".join(lines[:max_lines])
        term_set = set(terms)
        scored: list[tuple[float, int]] = []
        for idx, line in enumerate(lines):
            tokens = set(tokenize_code(line))
            hits = len(term_set & tokens)
            if hits:
                scored.append((hits, idx))
        if not scored:
            return "\n".join(lines[:max_lines])
        scored.sort(key=lambda pair: (-pair[0], pair[1]))
        chosen: set[int] = set()
        for _score, idx in scored[:3]:
            for line_idx in range(max(0, idx - 2), min(len(lines), idx + 3)):
                chosen.add(line_idx)
            if len(chosen) >= max_lines:
                break
        ordered = sorted(chosen)[:max_lines]
        return "\n".join(lines[i] for i in ordered)

    def _metrics(self, text: str, naive_paths: list[str], budget_limit: int,
                 deduped: int = 0, dedupe_saved: int = 0) -> dict:
        naive = sum(estimate_tokens(self.index.texts.get(path, "")) for path in naive_paths)
        used = estimate_tokens(text)
        saved = max(0, naive - used)
        return {
            "token_estimator": TOKEN_ESTIMATOR,
            "budget": budget_limit,
            "tokens_used": used,
            "baseline": "full file contents of selected results",
            "naive_tokens": naive,
            "saved_tokens": saved,
            "saved_percent": round(100.0 * saved / naive, 1) if naive else 0.0,
            "deduplicated_items": deduped,
            "dedupe_tokens_saved": dedupe_saved,
        }

    # -- public operations --------------------------------------------------
    def search(self, query: str, *, limit: int = DEFAULT_LIMIT, budget: int = DEFAULT_BUDGET,
               language: str | None = None, kind: str | None = None, path_prefix: str | None = None,
               fusion: str = "rrf", detail: str = "summary", dedupe: bool = True,
               ledger: ContextLedger | None = None) -> dict:
        if not isinstance(query, str) or not query.strip():
            raise UsageError("query is required")
        limit = _valid_limit(limit)
        budget = _valid_budget(budget)
        if detail not in ("summary", "signature", "snippet", "code"):
            raise UsageError("detail must be summary, signature, snippet or code")
        if ledger is None:
            ledger = current_ledger()
        ranked = self.rank(query, limit=limit, language=language, kind=kind,
                           path_prefix=path_prefix, fusion=fusion)
        out = _Budget(budget)
        local_seen: set[str] = set()
        results: list[dict] = []
        result_paths: list[str] = []
        deduped_total = saved_total = 0
        header = (f"# search: {_clip_line(query, 100)} "
                  f"({ranked['total_candidates']} candidates, fusion={fusion}, detail={detail})")
        out.try_add(header)
        for hit in ranked["hits"]:
            hit["terms"] = ranked["terms"]
            block, data, deduped, saved = self._file_block(
                hit["path"], hit, detail, out, ledger, local_seen, dedupe)
            deduped_total += deduped
            saved_total += saved
            if block is None:
                if out.truncated:
                    break
                continue
            data["text"] = block
            results.append(data)
            result_paths.append(data["path"])
        if not results:
            out.try_add("No matching files.")
        metrics = self._metrics(out.text, sorted(set(result_paths)),
                                budget, deduped_total, saved_total)
        data = {"query": query, "filters": ranked["filters"], "fusion": fusion, "detail": detail,
                "results": results, "count": len(results),
                "truncated": out.truncated or ranked["total_candidates"] > len(results),
                "metrics": metrics}
        if ledger is not None:
            ledger.record_call("search", query, result_paths)
        return {"text": out.text, "data": data}

    def repo_map(self, query: str | None = None, *, budget: int = DEFAULT_BUDGET,
                 max_files: int = 60, max_symbols: int = 8, fusion: str = "rrf",
                 language: str | None = None, ledger: ContextLedger | None = None,
                 dedupe: bool = False) -> dict:
        budget = _valid_budget(budget)
        max_files = _valid_limit(max_files, "max_files", MAX_MAP_FILES)
        max_symbols = _valid_limit(max_symbols, "max_symbols", 100)
        if ledger is None:
            ledger = current_ledger()
        if query:
            ranked = self.rank(query, limit=max_files, fusion=fusion, language=language)
            paths = [hit["path"] for hit in ranked["hits"]]
            matched_map = {hit["path"]: hit.get("matched_symbols", []) for hit in ranked["hits"]}
        else:
            allowed = [p for p in self.paths if not language or self.index.files[p]["language"] == language]
            allowed.sort(key=lambda p: (-self._importance(p), p))
            paths = allowed[:max_files]
            matched_map = {}
        out = _Budget(budget)
        files_data: list[dict] = []
        truncated_files = 0
        local_seen: set[str] = set()
        deduped_total = saved_total = 0
        header = (f"# repo map: {len(self.index.files)} files, {len(self.index.symbols)} symbols"
                  + (f"; query={_clip_line(query, 80)}" if query else "")
                  + f" (budget {budget})")
        out.try_add(header)
        for path in paths:
            record = self.index.files[path]
            symbols = matched_map.get(path) or self.index.file_symbols(path)
            if not symbols:
                symbols = []
            # Prefer definitions over headings; markdown keeps headings.
            if record["language"] != "markdown":
                symbols = [s for s in symbols if s["kind"] != "heading"]
            symbols_sorted = sorted(symbols, key=lambda s: (s["line"], s["qualname"]))
            chosen = symbols_sorted[:max_symbols]
            lines = [path]
            for symbol in chosen:
                lines.append(self._symbol_line(symbol))
            if not symbols_sorted:
                lines.append(f"  {record['language']} file, {record['size']} bytes")
            block = "\n".join(lines)
            if not out.try_add(block):
                truncated_files += 1
                if out.truncated:
                    break
                continue
            files_data.append({
                "path": path, "language": record["language"],
                "symbols": [{"name": s["name"], "qualname": s["qualname"], "kind": s["kind"],
                             "line": s["line"], "signature": s["signature"]} for s in chosen],
                "omitted_symbols": max(0, len(symbols_sorted) - len(chosen)),
            })
        if not files_data:
            out.try_add("No indexed files.")
        naive_paths = [item["path"] for item in files_data]
        metrics = self._metrics(out.text, naive_paths, budget, deduped_total, saved_total)
        # Also report the whole-repository naive baseline for map compression.
        repo_naive = sum(estimate_tokens(text) for text in self.index.texts.values())
        metrics["whole_repo_tokens"] = repo_naive
        metrics["whole_repo_saved_percent"] = (round(100.0 * max(0, repo_naive - metrics["tokens_used"]) / repo_naive, 1)
                                               if repo_naive else 0.0)
        data = {"query": query, "files": files_data, "count": len(files_data),
                "truncated": out.truncated or truncated_files > 0 or len(paths) > len(files_data),
                "omitted_files": max(0, len(paths) - len(files_data)),
                "index": self.index.summary(), "metrics": metrics}
        if ledger is not None:
            ledger.record_call("map", query or "", [item["path"] for item in files_data])
        return {"text": out.text, "data": data}

    def symbol(self, name: str, *, budget: int = DEFAULT_BUDGET, limit: int = 5,
               include_dependencies: bool = True, detail: str = "code",
               dedupe: bool = True, ledger: ContextLedger | None = None) -> dict:
        if not isinstance(name, str) or not name.strip():
            raise UsageError("symbol name is required")
        name = name.strip()
        budget = _valid_budget(budget)
        limit = _valid_limit(limit)
        if detail not in ("signature", "code"):
            raise UsageError("detail must be signature or code")
        if ledger is None:
            ledger = current_ledger()
        matches = self.index.find_symbols(name, exact=True, limit=limit)
        suggestions: list[dict] = []
        if not matches:
            suggestions = self.index.find_symbols(name, exact=False, limit=5)
        out = _Budget(budget)
        local_seen: set[str] = set()
        results: list[dict] = []
        deduped_total = saved_total = 0
        out.try_add(f"# symbol: {name} ({len(matches)} match(es))")
        if not matches:
            out.try_add("No exact symbol. Suggestions: " +
                        (", ".join(s["qualname"] for s in suggestions) if suggestions else "none"))
            data = {"symbol": name, "matches": [], "suggestions": [
                {"qualname": s["qualname"], "path": s["path"], "line": s["line"],
                 "kind": s["kind"], "signature": s["signature"]} for s in suggestions],
                "metrics": self._metrics(out.text, [], budget)}
            if ledger is not None:
                ledger.record_call("symbol", name, [])
            return {"text": out.text, "data": data}
        naive_paths: list[str] = []
        for symbol in matches:
            path = symbol["path"]
            record = self.index.files[path]
            text = self.index.texts.get(path, "")
            lines = text.splitlines()
            code_lines = lines[max(0, symbol["line"] - 1):symbol["end_line"]]
            if len(code_lines) > 80:
                code_lines = code_lines[:80] + ["..."]
            code = "\n".join(code_lines)
            header = f"{path}:{symbol['line']}-{symbol['end_line']} {symbol['kind']} {symbol['signature']}"
            item: dict = {"name": symbol["name"], "qualname": symbol["qualname"], "kind": symbol["kind"],
                          "path": path, "language": record["language"], "line": symbol["line"],
                          "end_line": symbol["end_line"], "signature": symbol["signature"],
                          "doc": symbol["doc"]}
            if symbol["doc"]:
                header += f"\n  doc: {symbol['doc']}"
            calls = sorted({callee for caller, callee in record["refs"] if caller == symbol["qualname"] and callee})
            item["calls"] = calls[:20]
            if detail == "code" and code:
                naive_paths.append(path)
                digest = hashlib.sha256(code.encode("utf-8", "replace")).hexdigest()[:20]
                already = None
                if dedupe and digest in local_seen:
                    already = "current response"
                elif dedupe and ledger is not None:
                    already = ledger.lookup(code)
                if already:
                    marker = f"  [already sent: {path}:{symbol['line']}-{symbol['end_line']}]"
                    if out.try_add(header + "\n" + marker):
                        item["deduped"] = True
                        deduped_total += 1
                        saved = max(0, estimate_tokens(code) - estimate_tokens(marker))
                        saved_total += saved
                        if ledger is not None:
                            ledger.record_dedupe(saved)
                        results.append(item)
                    else:
                        break
                else:
                    block = header + "\n```\n" + code + "\n```"
                    if out.try_add(block):
                        item["code"] = code
                        local_seen.add(digest)
                        if ledger is not None:
                            ledger.remember(code, f"{path}:{symbol['line']}-{symbol['end_line']}")
                        results.append(item)
                    elif out.try_add(header):
                        item["truncated_code"] = True
                        results.append(item)
                    else:
                        break
            else:
                if out.try_add(header):
                    results.append(item)
                else:
                    break
            if include_dependencies:
                deps = sorted(self.index.edges.get(path, {}).items(), key=lambda kv: (-kv[1], kv[0]))[:6]
                dep_items = []
                for dep_path, weight in deps:
                    dep_symbols = self.index.file_symbols(dep_path)
                    if self.index.files[dep_path]["language"] != "markdown":
                        dep_symbols = [s for s in dep_symbols if s["kind"] != "heading"]
                    dep_symbols = sorted(dep_symbols, key=lambda s: s["line"])[:4]
                    sigs = "; ".join(_clip_line(s["signature"] or s["name"], 80) for s in dep_symbols)
                    line = f"  dep {dep_path}" + (f": {sigs}" if sigs else "")
                    if out.try_add(line):
                        dep_items.append({"path": dep_path, "weight": round(weight, 2),
                                          "symbols": [s["qualname"] for s in dep_symbols]})
                    else:
                        break
                if dep_items:
                    item["dependencies"] = dep_items
        metrics = self._metrics(out.text, sorted(set(naive_paths)), budget, deduped_total, saved_total)
        data = {"symbol": name, "matches": results, "suggestions": [],
                "truncated": out.truncated, "metrics": metrics}
        if ledger is not None:
            ledger.record_call("symbol", name, [item["path"] for item in results])
        return {"text": out.text, "data": data}

    def context(self, query: str, *, budget: int = DEFAULT_BUDGET, focus: list[str] | None = None,
                include_dependencies: bool = True, include_code: bool = False,
                detail: str = "auto", fusion: str = "rrf", limit: int = 8,
                dedupe: bool = True, ledger: ContextLedger | None = None,
                language: str | None = None, include_architecture: bool = True,
                include_recent: bool = True, recent_commits: int = 10,
                full_code: bool = False) -> dict:
        if not isinstance(query, str):
            raise UsageError("query must be a string")
        if not query.strip() and not focus:
            raise UsageError("query or focus is required")
        budget = _valid_budget(budget)
        limit = _valid_limit(limit)
        if detail not in ("map", "snippets", "code", "auto"):
            raise UsageError("detail must be map, snippets, code or auto")
        if detail == "code":
            include_code = True
        if ledger is None:
            ledger = current_ledger()
        session = ledger.session_summary() if ledger is not None else None
        boost: dict[str, float] = {}
        focus_items: list[dict] = []
        for entry in focus or []:
            if not isinstance(entry, str) or not entry.strip():
                continue
            entry = entry.strip()
            if entry in self.index.files:
                boost[entry] = max(boost.get(entry, 0.0), 1.0)
                focus_items.append({"focus": entry, "resolved": [entry]})
                continue
            found = self.index.find_symbols(entry, exact=True, limit=5)
            if found:
                boost[found[0]["path"]] = max(boost.get(found[0]["path"], 0.0), 1.0)
                for dep in list(self.index.edges.get(found[0]["path"], {}))[:5]:
                    boost[dep] = max(boost.get(dep, 0.0), 0.5)
                focus_items.append({"focus": entry, "resolved": [s["path"] for s in found]})
            else:
                focus_items.append({"focus": entry, "resolved": []})
        ranked = self.rank(query or " ".join(focus or []), limit=limit, fusion=fusion,
                           boost_paths=boost, language=language)
        out = _Budget(budget)
        local_seen: set[str] = set()
        sent_signatures: set[tuple] = set()
        files_data: list[dict] = []
        deps_data: list[dict] = []
        deduped_total = saved_total = 0
        include_snippets = detail in ("snippets", "auto", "code")
        header = (f"# context: {_clip_line(query or 'focus', 100)} "
                  f"(budget {budget}, fusion={fusion}, detail={detail})")
        out.try_add(header)
        # Repository architecture overview (compact, optional within budget).
        architecture = None
        if include_architecture:
            architecture = self.index.architecture()
            dirs = ", ".join(f"{name}({count})" for name, count in architecture["directories"].items())
            out.add_if_fits(f"# architecture: {architecture['files']} files, "
                            f"{architecture['symbols']} symbols, {len(architecture['languages'])} languages"
                            + (f"; dirs: {_clip_line(dirs, 160)}" if dirs else ""))
            if architecture["hubs"]:
                hubs = ", ".join(f"{item['path']} (in {item['dependents']}/out {item['dependencies']})"
                                 for item in architecture["hubs"][:4])
                out.add_if_fits(f"# hubs: {_clip_line(hubs, 220)}")
            if architecture["cycles"]:
                cycles = "; ".join(" <-> ".join(group[:6]) for group in architecture["cycles"][:3])
                out.add_if_fits(f"# cycles ({architecture['cycle_count']}): {_clip_line(cycles, 200)}")
        # Recent Git history and working-tree changes.
        recent = None
        if include_recent:
            recent = self._recent(recent_commits)
            for commit in recent["commits"][:3]:
                files_part = ", ".join(commit["files"][:5])
                if len(commit["files"]) > 5:
                    files_part += f" (+{len(commit['files']) - 5})"
                out.add_if_fits(f"# recent {commit['sha']} {commit['date']} "
                                f"{_clip_line(commit['subject'], 80)}"
                                + (f" [{_clip_line(files_part, 120)}]" if files_part else ""))
            if recent["dirty"]:
                dirty_part = ", ".join(f"{item['status']} {item['path']}" for item in recent["dirty"][:6])
                out.add_if_fits(f"# uncommitted: {_clip_line(dirty_part, 200)}")
        # Continuity from earlier calls in this session (same ledger).
        if session and session.get("calls"):
            prior_queries = "; ".join(_clip_line(item["query"], 60)
                                      for item in session["queries"][-3:] if item.get("query"))
            prior_files = ", ".join(session["files"][-5:])
            line = f"# session: {session['calls']} prior call(s)"
            if prior_queries:
                line += f"; queries: {_clip_line(prior_queries, 140)}"
            if prior_files:
                line += f"; files: {_clip_line(prior_files, 140)}"
            out.add_if_fits(line)
        top_paths: list[str] = []
        # Primary ranked files.
        for hit in ranked["hits"]:
            path = hit["path"]
            record = self.index.files[path]
            symbols = hit.get("matched_symbols") or []
            if record["language"] != "markdown":
                symbols = [s for s in symbols if s["kind"] != "heading"]
            if not symbols:
                symbols = [s for s in self.index.file_symbols(path) if s["kind"] != "heading"][:5]
            item: dict = {"path": path, "score": round(hit.get("score", 0.0), 4),
                          "parts": {k: round(v, 4) for k, v in hit.get("parts", {}).items()},
                          "language": record["language"], "matched_symbols": [
                              {"name": s["name"], "qualname": s["qualname"], "kind": s["kind"],
                               "line": s["line"], "end_line": s["end_line"],
                               "signature": s["signature"]} for s in symbols[:6]]}
            base_lines = [f"{path} (score {hit.get('score', 0.0):.3f})"]
            for symbol in symbols[:4]:
                sig_key = (symbol["path"], symbol["line"], symbol["qualname"])
                if sig_key in sent_signatures:
                    continue
                sent_signatures.add(sig_key)
                base_lines.append(self._symbol_line(symbol))
            # Progressive code/snippet blocks for the strongest symbols/files.
            # Ledger state is updated only after the block actually fits the budget.
            want_code = include_code or detail == "code"
            want_snippet = include_snippets
            text = self.index.texts.get(path, "")
            added = False
            if want_code and symbols:
                target = symbols[0]
                variants: list[tuple[str, str, bool]] = []
                if full_code:
                    variants.append((text.rstrip("\n"), f"{path} (full file)", True))
                code_lines = text.splitlines()[max(0, target["line"] - 1):target["end_line"]]
                if len(code_lines) > 60:
                    code_lines = code_lines[:60] + ["..."]
                variants.append(("\n".join(code_lines),
                                 f"{path}:{target['line']}-{target['end_line']}", False))
                for code, label, is_full in variants:
                    if not code:
                        continue
                    digest = hashlib.sha256(code.encode("utf-8", "replace")).hexdigest()[:20]
                    already = None
                    if dedupe and digest in local_seen:
                        already = "current response"
                    elif dedupe and ledger is not None:
                        already = ledger.lookup(code)
                    if already:
                        marker = f"  [already sent: {label}]"
                        candidate = "\n".join(base_lines + [marker])
                        if out.try_add(candidate):
                            item["deduped"] = True
                            saved = max(0, estimate_tokens(code) - estimate_tokens(marker))
                            deduped_total += 1
                            saved_total += saved
                            if ledger is not None:
                                ledger.record_dedupe(saved)
                            added = True
                            break
                    else:
                        candidate = "\n".join(base_lines) + "\n```\n" + code + "\n```"
                        if out.try_add(candidate):
                            item["code"] = code
                            if is_full:
                                item["full_code"] = True
                            local_seen.add(digest)
                            if ledger is not None:
                                ledger.remember(code, label)
                            added = True
                            break
                if not added:
                    # Full code did not fit or no code variant fit: keep the
                    # signature map entry and mark the code as truncated.
                    item["truncated_code"] = True
                    if out.try_add("\n".join(base_lines)):
                        added = True
                    else:
                        break
            elif want_snippet and text:
                snippet = self._best_snippet(text, ranked["terms"])
                if snippet:
                    digest = hashlib.sha256(snippet.encode("utf-8", "replace")).hexdigest()[:20]
                    already = None
                    if dedupe and digest in local_seen:
                        already = "current response"
                    elif dedupe and ledger is not None:
                        already = ledger.lookup(snippet)
                    label = f"{path}:snippet"
                    if already:
                        marker = f"  [already sent: {label}]"
                        candidate = "\n".join(base_lines + [marker])
                        if out.try_add(candidate):
                            item["deduped"] = True
                            saved = max(0, estimate_tokens(snippet) - estimate_tokens(marker))
                            deduped_total += 1
                            saved_total += saved
                            if ledger is not None:
                                ledger.record_dedupe(saved)
                            added = True
                    else:
                        candidate = "\n".join(base_lines) + "\n```\n" + snippet + "\n```"
                        if out.try_add(candidate):
                            item["snippet"] = snippet
                            local_seen.add(digest)
                            if ledger is not None:
                                ledger.remember(snippet, label)
                            added = True
                    if not added:
                        item["truncated_code"] = True
                        if out.try_add("\n".join(base_lines)):
                            added = True
            if not added:
                if not out.try_add("\n".join(base_lines)):
                    break
                added = True
            files_data.append(item)
            top_paths.append(path)
            if len(files_data) >= limit:
                break
        # Dependency signatures (progressive detail: signatures, not full code).
        if include_dependencies and top_paths:
            dep_seen: set[str] = set(top_paths)
            for source in top_paths:
                deps = sorted(self.index.edges.get(source, {}).items(), key=lambda kv: (-kv[1], kv[0]))
                for dep_path, weight in deps[:6]:
                    if dep_path in dep_seen:
                        continue
                    dep_seen.add(dep_path)
                    record = self.index.files[dep_path]
                    dep_symbols = [s for s in self.index.file_symbols(dep_path)
                                   if record["language"] == "markdown" or s["kind"] != "heading"]
                    dep_symbols = sorted(dep_symbols, key=lambda s: s["line"])[:4]
                    sigs = "; ".join(_clip_line(s["signature"] or s["name"], 80) for s in dep_symbols)
                    kinds = sorted(self.index.edge_kinds.get(source, {}).get(dep_path, ()))
                    kind_tag = f" [{','.join(kinds)}]" if kinds else ""
                    line = f"  dep of {source}{kind_tag}: {dep_path}" + (f" — {sigs}" if sigs else "")
                    if out.try_add(line):
                        deps_data.append({"path": dep_path, "from": source,
                                          "weight": round(weight, 2), "kinds": kinds,
                                          "symbols": [s["qualname"] for s in dep_symbols]})
                    if len(deps_data) >= 12:
                        break
                if len(deps_data) >= 12:
                    break
        if not files_data:
            out.try_add("No relevant files.")
        naive_paths = top_paths + [d["path"] for d in deps_data]
        metrics = self._metrics(out.text, sorted(set(naive_paths)), budget, deduped_total, saved_total)
        data = {"query": query, "focus": focus_items, "fusion": fusion, "detail": detail,
                "files": files_data, "dependencies": deps_data,
                "truncated": out.truncated, "metrics": metrics,
                "index": self.index.summary()}
        if architecture is not None:
            data["architecture"] = architecture
        if recent is not None:
            data["recent_changes"] = recent
        if session is not None:
            data["session"] = session
        if ledger is not None:
            ledger.record_call("context", query or " ".join(focus or []),
                               top_paths + [d["path"] for d in deps_data])
        return {"text": out.text, "data": data}

def retriever_for(index: CodeIndex) -> Retriever:
    if index._retriever is None:
        index._retriever = Retriever(index)
    return index._retriever


def get_retriever(repo: str, *, includes=(), excludes=(), cache: bool = True) -> tuple[CodeIndex, Retriever]:
    index = build_index(repo, includes=includes, excludes=excludes, cache=cache)
    return index, retriever_for(index)
