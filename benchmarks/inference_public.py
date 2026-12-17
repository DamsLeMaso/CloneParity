"""Reproduce static inference measurements on a pinned local public checkout.

No code from the measured project is imported or executed; reads committed
Git blobs, not mutable checkout files. Parser timing excludes Git reads.
"""
import argparse
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.inference import (MAX_FILES, MAX_BYTES, MAX_FILE_BYTES,
                                   python_graph, dotnet_graph, owners)
from cloneparity.manifest_graph import is_typescript_manifest, typescript_graph, rust_graph


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--ref", required=True, help="reviewed exact commit or tag")
    parser.add_argument("--language", choices=("python", "dotnet", "typescript", "rust"), required=True)
    parser.add_argument("--prefix", default="")
    parser.add_argument("--source-root", action="append", default=[])
    parser.add_argument("--changed", action="append", default=[])
    parser.add_argument("--runs", type=int, default=20, choices=range(1, 101))
    args = parser.parse_args()
    def git(*argv):
        return subprocess.check_output(["git", "-C", args.repo, *argv])
    commit = git("rev-parse", "--verify", "--end-of-options", args.ref + "^{commit}").decode().strip()
    def matches(path):
        if args.language == "typescript":
            return is_typescript_manifest(path)
        if args.language == "rust":
            return Path(path).name == "Cargo.toml"
        suffix = (".py",) if args.language == "python" else (".csproj", ".fsproj", ".vbproj")
        return path.lower().endswith(suffix)
    start = time.perf_counter()
    files, total = {}, 0
    for row in git("ls-tree", "-r", "-l", "-z", commit).split(b"\0"):
        if not row:
            continue
        meta, name = row.split(b"\t", 1)
        mode, kind, oid, size = meta.split()
        path = name.decode("utf-8", errors="strict")
        if kind != b"blob" or not path.startswith(args.prefix) or not matches(path):
            continue
        if mode not in {b"100644", b"100755"}:
            raise SystemExit("unsupported blob mode")
        n = int(size)
        if n > MAX_FILE_BYTES or total + n > MAX_BYTES or len(files) >= MAX_FILES:
            raise SystemExit("benchmark input budget exceeded")
        raw = git("cat-file", "blob", oid.decode())
        if len(raw) != n:
            raise SystemExit("blob size mismatch")
        files[path] = raw
        total += n
    io_ms = (time.perf_counter() - start) * 1000
    if not files:
        raise SystemExit("no matching files")
    def build():
        return (python_graph(files, args.source_root or [".", "src"])
                if args.language == "python" else {"dotnet": dotnet_graph, "typescript": typescript_graph,
                                                    "rust": rust_graph}[args.language](files))
    build()
    elapsed = []
    for _ in range(args.runs):
        start = time.perf_counter()
        graph = build()
        elapsed.append((time.perf_counter() - start) * 1000)
    direct = set(args.changed)
    if args.language != "python":
        direct, _, _ = owners(files, direct, graph.linked_inputs)
    print(json.dumps({"commit": commit, "files": len(files), "bytes": total, "edges": graph.edge_count,
                      "issues": graph.issue_count, "changed": args.changed,
                      "affected": graph.affected(direct), "git_read_ms": io_ms,
                      "parser_median_ms": statistics.median(elapsed), "parser_min_ms": min(elapsed),
                      "parser_max_ms": max(elapsed), "runs": args.runs,
                      "full_validation_required": True, "tests_executed": False}, indent=2))


if __name__ == "__main__":
    main()
