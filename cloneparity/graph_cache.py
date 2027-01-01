"""One bounded, opt-in cache slot for advisory graphs, never test verdicts."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

from .gitutil import stat_change_ns
from .inference import (Graph, MAX_EDGES, MAX_ISSUES, MAX_LINKED_INPUTS,
                        MAX_FILE_BYTES, FACT_WARNINGS, python_facts, python_graph)

MAGIC = "cloneparity-advisory-graph-v1"
FILENAME = "cloneparity-graph-v1.json"
MAX_CACHE_BYTES = 16 * 1024 * 1024


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _parser_key():
    h = hashlib.sha256()
    h.update(_json([MAGIC, sys.implementation.name, sys.version]))
    for module in ("inference.py", "manifest_graph.py", "graph_cache.py"):
        raw = Path(__file__).with_name(module).read_bytes()
        h.update(len(raw).to_bytes(8, "big"))
        h.update(raw)
    return h.hexdigest()


def graph_key(files, language, roots, parser_key=None):
    h = hashlib.sha256()
    def add(raw):
        h.update(len(raw).to_bytes(8, "big"))
        h.update(raw)
    add(_json([parser_key or _parser_key(), language, roots]))
    for path in sorted(files):
        add(path.encode("utf-8"))
        add(files[path])
    return h.hexdigest()


def _pack(graph):
    nodes = sorted(graph.edges)
    index = {name: n for n, name in enumerate(nodes)}
    return {"edges": [sorted(index[p] for p in graph.edges[name]) for name in nodes],
            "issues": graph.issues, "issue_count": graph.issue_count,
            "linked": [[index[p], sorted(hints)] for p, hints in sorted(graph.linked_inputs.items()) if hints]}


def _unpack(payload, nodes):
    if not isinstance(payload, dict) or set(payload) != {"edges", "issues", "issue_count", "linked"}:
        raise ValueError("bad cache payload")
    edges, issues, count, linked = (payload[k] for k in ("edges", "issues", "issue_count", "linked"))
    if not isinstance(edges, list) or len(edges) != len(nodes):
        raise ValueError("bad cache node count")
    graph = Graph(nodes)
    for i, targets in enumerate(edges):
        if (not isinstance(targets, list) or len(targets) > len(nodes)
                or any(type(n) is not int or not 0 <= n < len(nodes) or n == i for n in targets)
                or targets != sorted(set(targets))):
            raise ValueError("bad cached edges")
        if graph.edge_count + len(targets) > MAX_EDGES:
            raise ValueError("cached edge budget exceeded")
        graph.edges[nodes[i]].update(nodes[n] for n in targets)
        graph.edge_count += len(targets)
    if (type(count) is not int or not isinstance(issues, list) or len(issues) != min(count, MAX_ISSUES)
            or count < 0 or any(not isinstance(x, dict) or set(x) != {"path", "reason"}
                or not isinstance(x["path"], str) or x["path"] not in graph.edges
                or not isinstance(x["reason"], str) or len(x["reason"]) > 8192 for x in issues)):
        raise ValueError("bad cached issues")
    graph.issue_count, graph.issues = count, issues
    if not isinstance(linked, list) or len(linked) > len(nodes):
        raise ValueError("bad cached linked inputs")
    total = 0
    for item in linked:
        if not isinstance(item, list) or len(item) != 2:
            raise ValueError("bad linked input")
        i, hints = item
        if (type(i) is not int or not 0 <= i < len(nodes) or nodes[i] in graph.linked_inputs
                or not isinstance(hints, list) or not hints):
            raise ValueError("bad linked input owner")
        total += len(hints)
        if total > MAX_LINKED_INPUTS:
            raise ValueError("cached linked input budget exceeded")
        for hint in hints:
            if (not isinstance(hint, list) or len(hint) != 2 or not isinstance(hint[0], str)
                    or not hint[0] or len(hint[0]) > 4096 or type(hint[1]) is not bool):
                raise ValueError("bad linked input hint")
            graph.linked_inputs[nodes[i]].add(tuple(hint))
    return graph


def _regular(path):
    st = path.lstat()
    if (not stat.S_ISREG(st.st_mode) or st.st_size > MAX_CACHE_BYTES or st.st_nlink != 1
            or getattr(st, "st_file_attributes", 0) & 0x400):
        raise ValueError("unsafe or oversized graph cache")
    return st


def _load(path):
    before = _regular(path)
    before_change = stat_change_ns(before, path=path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError("unsafe or oversized graph cache") from exc
    try:
        opened = os.fstat(fd)
        if ((opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                or not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or opened.st_size != before.st_size or opened.st_size > MAX_CACHE_BYTES
                or getattr(opened, "st_file_attributes", 0) & 0x400):
            raise ValueError("unsafe or oversized graph cache")
        chunks = []
        remaining = MAX_CACHE_BYTES + 1
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        after = os.fstat(fd)
        after_change = stat_change_ns(after, fd=fd)
    finally:
        os.close(fd)
    stamp = lambda st, change: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, change, st.st_mode)
    if len(raw) > MAX_CACHE_BYTES:
        raise ValueError("oversized graph cache")
    if len(raw) != before.st_size or stamp(before, before_change) != stamp(after, after_change):
        raise ValueError("graph cache changed while reading")
    envelope = json.loads(raw)
    if not isinstance(envelope, dict) or envelope.get("format") != MAGIC:
        raise ValueError("not a CloneParity graph cache")
    return envelope


def _module_name(value, empty=False, star=False):
    return (isinstance(value, str) and len(value) <= MAX_FILE_BYTES and
            ((empty and value == "") or (star and value == "*") or
             all(part.isidentifier() for part in value.split("."))))


def _valid_facts(facts):
    if facts is None:
        return True
    if not isinstance(facts, list) or len(facts) > MAX_FILE_BYTES:
        return False
    for event in facts:
        if not isinstance(event, list) or not event:
            return False
        kind = event[0]
        if kind == "i" and len(event) == 2 and _module_name(event[1]):
            continue
        if (kind == "f" and len(event) == 4 and type(event[1]) is int
                and 0 <= event[1] <= MAX_FILE_BYTES and _module_name(event[2], empty=True)
                and isinstance(event[3], list) and event[3]
                and all(_module_name(alias, star=True) for alias in event[3])):
            continue
        if (kind == "w" and len(event) == 2 and isinstance(event[1], str)
                and event[1] in FACT_WARNINGS):
            continue
        return False
    return True


def _old_facts(old, parser_key):
    if not isinstance(old, dict) or old.get("parser_key") != parser_key:
        return {}
    facts = old.get("python_facts")
    if not isinstance(facts, dict) or old.get("facts_checksum") != _digest(_json(facts)):
        return {}
    return facts


def cached_graph(directory, files, language, roots, build, *, incremental_python=False):
    """Caller supplies an approved external directory. No verdict reuse.

    Python incremental mode caches syntax facts only. All import edges are
    resolved afresh against the complete current index on any graph miss.
    """
    if directory is None:
        return build(), {"status": "disabled"}
    path = Path(directory) / FILENAME
    try:
        parser_key = _parser_key()
        key = graph_key(files, language, roots, parser_key)
    except (OSError, ValueError):
        return build(), {"status": "unavailable"}
    replace_allowed = False
    old = None
    try:
        old = _load(path)
        replace_allowed = True
        if old.get("key") == key and old.get("checksum") == _digest(_json(old.get("payload"))):
            return _unpack(old["payload"], sorted(files)), {"status": "hit", "key": key}
    except FileNotFoundError:
        replace_allowed = True
    except (OSError, ValueError, RecursionError, KeyError):
        pass
    result = {"status": "miss", "key": key, "stored": False}
    facts = None
    if incremental_python and language == "python":
        try:
            previous = _old_facts(old, parser_key)
        except (ValueError, RecursionError):
            previous = {}
        facts = {}
        parsed = reused = facts_bytes = 0
        keep_facts = True
        def provide(name, raw):
            nonlocal parsed, reused, facts_bytes, keep_facts
            content_hash = _digest(raw)
            item = previous.get(name)
            if (isinstance(item, list) and len(item) == 2 and item[0] == content_hash
                    and _valid_facts(item[1])):
                current = item[1]
                reused += 1
            else:
                current = python_facts(raw, name)
                parsed += 1
            if keep_facts:
                entry = [content_hash, current]
                facts_bytes += len(_json([name, entry])) + 1
                if facts_bytes <= MAX_CACHE_BYTES:
                    facts[name] = entry
                else:
                    facts.clear()
                    keep_facts = False
            return current
        graph = python_graph(files, roots, provide)
        if not keep_facts:
            facts = None
        result.update(parsed_files=parsed, reused_facts=reused, facts_stored=False)
    else:
        graph = build()
    if not replace_allowed:
        result["reason"] = "existing unrecognized or unsafe cache preserved"
        return graph, result
    temp = None
    try:
        payload = _pack(graph)
        envelope = {"format": MAGIC, "key": key, "checksum": _digest(_json(payload)), "payload": payload}
        raw = _json(envelope)
        if len(raw) > MAX_CACHE_BYTES:
            result["reason"] = "cache size budget exceeded"
            return graph, result
        if facts is not None:
            candidate = dict(envelope, parser_key=parser_key, python_facts=facts,
                             facts_checksum=_digest(_json(facts)))
            expanded = _json(candidate)
            if len(expanded) <= MAX_CACHE_BYTES:
                raw = expanded
                result["facts_stored"] = True
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".cp-graph-", delete=False) as stream:
            temp = Path(stream.name)
            stream.write(raw)
        # Never overwrite a foreign file that appeared after an initial miss.
        # The private directory remains a trust boundary for replacement races.
        if os.path.lexists(path):
            _load(path)
            os.replace(temp, path)
        else:
            os.link(temp, path)  # atomic no-clobber publication; safe failure if unsupported
        result["stored"] = True
    except (OSError, ValueError, RecursionError):
        result["reason"] = "cache write unavailable"
        if facts is not None:
            result["facts_stored"] = False
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                result["cleanup_warning"] = "temporary cache file could not be removed"
    return graph, result
