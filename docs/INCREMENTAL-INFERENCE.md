# Incremental Python inference (advisory)

When `infer --language python --cache-dir <existing external directory>` is
used, CloneParity can reuse syntax facts from unchanged Python files even
when the complete graph cache misses. File content is hashed; timestamps do
not authorize reuse. Facts record import names, relative import levels and
known diagnostic events, not source text or executable objects. On every
miss all edges are resolved against the current complete module index, so
adding, deleting, renaming or moving modules and changing source roots does
not reuse stale edges. Exact graph hits still use the existing fast path.

The single cache slot remains bounded at 16 MiB. If fact metadata does not
fit, the graph alone is stored when possible. Cache writes are optional;
malformed or unsupported entries do not stop fresh analysis. The directory
must remain private and trusted: checksums are not signatures. No test
results, acceptance decisions or permissions are cached.

## Reproduction

    python -m unittest discover -s tests -p test_incremental_graph.py -v
    python benchmarks/incremental_inference.py

The benchmark uses Requests if already installed and a generated 2,000-file
Python project. It reads no remote code, executes no project code and alters
only in-memory source bytes and a temporary cache. It compares a full fresh
parser against incremental graph recomputation after one file edit; every
result must match. Timings include graph resolution and cache I/O, but
exclude reading source files, Git and test execution. Results depend on the
workload and hardware.
