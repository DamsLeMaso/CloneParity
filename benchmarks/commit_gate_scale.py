"""Measure committed-delta extraction on generated, real Git trees.

Uses fast-import to avoid creating huge working trees. Does not benchmark
checkout, source capture, builds or test execution. No external dependencies.
"""
import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.commit_delta import committed_delta


def measure(count, repeats):
    with tempfile.TemporaryDirectory(prefix="cp-scale-") as temp:
        root = Path(temp) / "repo.git"
        root.mkdir()
        env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
                   GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid")
        def git(*args, **kwargs):
            return subprocess.check_output(["git", *args], cwd=root, env=env, **kwargs)
        git("init", "--bare", "-q")
        def name(i):
            return f"packages/p{i // 1000:05d}/src/f{i:07d}.txt"
        start = time.perf_counter()
        script = Path(temp) / "import.txt"
        with script.open("wb") as stream:
            def write(value):
                stream.write(value.encode("ascii"))
            write("blob\nmark :1\ndata 2\na\n\nblob\nmark :2\ndata 2\nb\n\n")
            write("commit refs/heads/base\nmark :3\ncommitter Fixture <fixture@example.invalid> 1700000000 +0000\ndata 4\nbase\n")
            for i in range(count):
                write(f"M 100644 :1 {name(i)}\n")
            write("\n")
            for mark, size in enumerate((1, 100, 1000), 4):
                write(f"commit refs/heads/change-{size}\nmark :{mark}\ncommitter Fixture <fixture@example.invalid> 1700000001 +0000\ndata 6\nchange\nfrom :3\n")
                for i in range(size):
                    write(f"M 100644 :2 {name(i)}\n")
                write("\n")
            write("done\n")
        with script.open("rb") as stream:
            subprocess.check_call(["git", "fast-import", "--quiet"], cwd=root, env=env, stdin=stream)
        creation_seconds = time.perf_counter() - start
        base = git("rev-parse", "refs/heads/base").decode().strip()
        cases = []
        for size in (1, 100, 1000):
            candidate = git("rev-parse", f"refs/heads/change-{size}").decode().strip()
            expected = sorted((name(i), "changed") for i in range(size))
            samples = []
            for i in range(repeats + 1):
                start = time.perf_counter()
                actual = committed_delta(root, env, base, candidate)
                elapsed = (time.perf_counter() - start) * 1000
                if actual != expected:
                    raise RuntimeError("committed delta differs from generated ground truth")
                if i:
                    samples.append(elapsed)
            cases.append({"changed_files": size, "median_ms": statistics.median(samples),
                          "min_ms": min(samples), "max_ms": max(samples), "samples_ms": samples})
        return {"tracked_paths": count, "creation_seconds": creation_seconds, "base": base, "cases": cases}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--files", type=int, default=100000, choices=(10000, 100000, 1000000))
    p.add_argument("--runs", type=int, default=5, choices=range(1, 21))
    args = p.parse_args()
    result = measure(args.files, args.runs)
    result.update(python=sys.version.split()[0], platform=platform.platform(),
                  git=subprocess.check_output(["git", "--version"], text=True).strip(),
                  scope="committed delta only; generated bare repository", tests_executed=False)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
