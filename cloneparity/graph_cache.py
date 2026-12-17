"""One bounded, opt-in cache slot for advisory graphs, never test verdicts."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

from .inference import Graph, MAX_EDGES, MAX_ISSUES, MAX_LINKED_INPUTS

MAGIC = "cloneparity-advisory-graph-v1"
FILENAME = "cloneparity-graph-v1.json"
MAX_CACHE_BYTES = 16 * 1024 * 1024


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def graph_key(files, language, roots):
    h = hashlib.sha256()
    def add(raw):
        h.update(len(raw).to_bytes(8, "big"))
        h.update(raw)
    add(_json([MAGIC, sys.implementation.name, sys.version, language, roots]))
    for module in ("inference.py", "manifest_graph.py", "graph_cache.py"):
        add(Path(__file__).with_name(module).read_bytes())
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


def _load(path):
    _regular(path)
    with path.open("rb") as stream:
        raw = stream.read(MAX_CACHE_BYTES + 1)
    if len(raw) > MAX_CACHE_BYTES:
        raise ValueError("oversized graph cache")
    envelope = json.loads(raw)
    if not isinstance(envelope, dict) or envelope.get("format") != MAGIC:
        raise ValueError("not a CloneParity graph cache")
    return envelope


def cached_graph(directory, files, language, roots, build):
    """Caller supplies an approved, existing external directory. No verdict reuse."""
    if directory is None:
        return build(), {"status": "disabled"}
    path = Path(directory) / FILENAME
    try:
        key = graph_key(files, language, roots)
    except (OSError, ValueError):
        return build(), {"status": "unavailable"}
    replace_allowed = False
    try:
        old = _load(path)
        replace_allowed = True
        if old.get("key") == key and old.get("checksum") == _digest(_json(old.get("payload"))):
            return _unpack(old["payload"], sorted(files)), {"status": "hit", "key": key}
    except FileNotFoundError:
        replace_allowed = True
    except (OSError, ValueError, RecursionError, KeyError):
        pass
    graph = build()
    result = {"status": "miss", "key": key, "stored": False}
    if not replace_allowed:
        result["reason"] = "existing unrecognized or unsafe cache preserved"
        return graph, result
    temp = None
    try:
        payload = _pack(graph)
        raw = _json({"format": MAGIC, "key": key, "checksum": _digest(_json(payload)), "payload": payload})
        if len(raw) > MAX_CACHE_BYTES:
            result["reason"] = "cache size budget exceeded"
            return graph, result
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".cp-graph-", delete=False) as stream:
            temp = Path(stream.name)
            stream.write(raw)
        # Avoid replacing a user file which appeared since the initial read.
        if os.path.lexists(path):
            _load(path)
        os.replace(temp, path)
        result["stored"] = True
    except (OSError, ValueError, RecursionError):
        result["reason"] = "cache write unavailable"
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                result["cleanup_warning"] = "temporary cache file could not be removed"
    return graph, result
