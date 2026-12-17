"""Benchmark the actual assurance CLI on independent real NetworkX test suites.

Requires installed NetworkX 3.6.1 and pytest; no download or source edits
outside a temporary Git repository. The declared graph is a fixture, not
an inference of NetworkX's true dependency graph.
"""
import argparse
import importlib.metadata as md
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
SUITES = ("components", "shortest_paths", "traversal")


def measure(repeats):
    dist = md.distribution("networkx")
    if dist.version != "3.6.1":
        raise ValueError("benchmark requires NetworkX 3.6.1")
    env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONDONTWRITEBYTECODE="1",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
               GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid")
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTHONPATH", None)
    with tempfile.TemporaryDirectory(prefix="cp-assurance-nx-") as tmp:
        parent = Path(tmp)
        root = parent / "source"
        root.mkdir()
        shutil.copytree(dist.locate_file("networkx"), root / "networkx",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=root, env=env, text=True).strip()
        git("init", "-q")
        git("config", "core.autocrlf", "false")
        git("add", ".")
        git("commit", "-qm", "NetworkX fixture baseline")
        base = git("rev-parse", "HEAD")
        path = root / "networkx/algorithms/components/connected.py"
        path.write_bytes(path.read_bytes() + b"\n# fixture edit for assurance measurement\n")
        original = path.read_bytes()
        original_status = git("status", "--porcelain")
        tests = ["networkx/algorithms/" + name + "/tests" for name in SUITES]
        command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
        components = {name: {"paths": ["networkx/algorithms/" + name + "/"],
                             "command": command + [suite],
                             "depends_on": [] if name == "components" else ["components"]}
                      for name, suite in zip(SUITES, tests)}
        components["unused"] = {"paths": ["unrelated/"], "command": command + [tests[0]]}
        policy = parent / "policy.json"
        policy.write_text(json.dumps({"schema": 1, "base": base,
                         "full": command + tests, "components": components}), encoding="utf-8")
        cli = [sys.executable, "-m", "cloneparity", "assure", "--repo", str(root),
               "--policy", str(policy), "--affected", "--timeout", "120"]
        def invoke(extra, expected):
            proc = subprocess.run(cli + extra, cwd=PACKAGE, env=env, capture_output=True,
                                  text=True, timeout=600)
            if proc.returncode != expected:
                raise RuntimeError("unexpected assurance exit: " + proc.stderr[-2000:] + proc.stdout[-2000:])
            return json.loads(proc.stdout)
        plan = invoke(["--plan"], 0)
        if plan["scope"] != "affected" or len(plan["impact"]["commands"]) != 3:
            raise RuntimeError("fixture did not select three independent commands")
        pins = ["--expect-policy", plan["policy_sha256"], "--expect-snapshot", plan["snapshot_sha256"]]
        modes = [("separate_serial", []), ("shared_serial", ["--jobs", "1"]),
                 ("shared_parallel", ["--jobs", "3"])]
        samples = {name: [] for name, _ in modes}
        for n in range(repeats):
            for name, extra in modes if n % 2 == 0 else list(reversed(modes)):
                start = time.monotonic()
                result = invoke(pins + extra, 2)
                elapsed = time.monotonic() - start
                if (result["acceptance"] != "partial_pass" or not result["source_unchanged"]
                        or len(result["proofs"]) != 3
                        or not all(p["status"] == "passed" and p["cleanup_ok"] for p in result["proofs"])
                        or path.read_bytes() != original or git("status", "--porcelain") != original_status
                        or git("rev-parse", "HEAD") != base):
                    raise RuntimeError("assurance evidence differs or source changed")
                if extra and (result["batch"]["seed_count"] != 1 or not result["batch"]["cleanup_ok"]):
                    raise RuntimeError("shared seed evidence invalid")
                samples[name].append(elapsed)
                print(json.dumps({"mode": name, "seconds": elapsed, "batch": result.get("batch"),
                                  "proofs": len(result["proofs"]), "status": result["acceptance"]}), flush=True)
        return {name: {"median_seconds": statistics.median(values), "samples": values}
                for name, values in samples.items()}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repeats", type=int, choices=range(1, 6), default=2)
    print(json.dumps(measure(p.parse_args().repeats), indent=2))
