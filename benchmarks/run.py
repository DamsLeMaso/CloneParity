"""Multi-language benchmark: real toolchains, known hidden dependencies.

Each scenario is a small project built with its real toolchain (Python,
Node.js, Rust, .NET, Java) whose test passes in the working tree only because
of local state a fresh clone does not have, a failure mode seen in real
projects. The runner creates the repository in a temporary directory, runs
`cloneparity check` on it and compares the reported causes with the expected
ones. Scenarios whose toolchain is missing are skipped, not counted.

    python benchmarks/run.py [--only NAME] [--markdown FILE] [--json FILE]

Exit code 0 when every scenario that ran found exactly the expected causes.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cloneparity import __version__  # noqa: E402
from cloneparity.engine import Options, analyze  # noqa: E402
from cloneparity.gitutil import remove_tree  # noqa: E402

PY = f'"{sys.executable}"' if " " in sys.executable else sys.executable

SCENARIOS = [
    {
        "name": "python-fixture-ignored-by-glob",
        "lang": "Python",
        "story": "A test fixture matches a broad ignore rule (*.json), so it was never committed.",
        "needs": [],
        "gitignore": "*.json\n__pycache__/\n",
        "tracked": {
            "test_parse.py": "import json, pathlib, unittest\n\n"
                             "class T(unittest.TestCase):\n"
                             "    def test_fixture(self):\n"
                             "        data = json.loads(pathlib.Path('tests/fixtures/orders.json').read_text())\n"
                             "        self.assertEqual(len(data), 2)\n",
        },
        "local": {"tests/fixtures/orders.json": "[1, 2]", "tests/fixtures/unused.json": "{}",
                  "notes.json": "{}"},
        "command": f"{PY} -m unittest -q test_parse",
        "expect": [("ignored", "tests/fixtures/orders.json", "commit")],
    },
    {
        "name": "python-env-variable",
        "lang": "Python",
        "story": "Tests read a service URL exported in the developer's shell profile.",
        "needs": [],
        "gitignore": "",
        "tracked": {"test_env.py": "import os, unittest\n\nclass T(unittest.TestCase):\n"
                                   "    def test_url(self):\n"
                                   "        self.assertTrue(os.environ['BENCH_API_URL'].startswith('http'))\n"},
        "local": {},
        "env": {"BENCH_API_URL": "http://localhost:9999", "BENCH_UNUSED": "1"},
        "env_names": ["BENCH_API_URL", "BENCH_UNUSED"],
        "command": f"{PY} -m unittest -q test_env",
        "expect": [("env", "BENCH_API_URL", "env")],
    },
    {
        "name": "python-local-edit-not-committed",
        "lang": "Python",
        "story": "A fix to a tracked module was tested but never committed.",
        "needs": [],
        "gitignore": "__pycache__/\n",
        "tracked": {"calc.py": "def add(a, b):\n    return a - b\n",
                    "test_calc.py": "import unittest, calc\n\nclass T(unittest.TestCase):\n"
                                    "    def test_add(self):\n        self.assertEqual(calc.add(2, 2), 4)\n"},
        "local": {"calc.py": "def add(a, b):\n    return a + b\n", "scratch.txt": "notes"},
        "command": f"{PY} -m unittest -q test_calc",
        "expect": [("modified", "calc.py", "commit")],
    },
    {
        "name": "node-untracked-module",
        "lang": "Node.js",
        "story": "A new module is imported by the code but was never `git add`-ed.",
        "needs": ["node"],
        "gitignore": "node_modules/\n",
        "tracked": {"package.json": '{"name": "bench", "version": "1.0.0", "private": true}\n',
                    "test.js": "const assert = require('assert');\n"
                               "const { slug } = require('./lib/slug');\n"
                               "assert.strictEqual(slug('Hello World'), 'hello-world');\n"
                               "console.log('ok');\n"},
        "local": {"lib/slug.js": "exports.slug = s => s.toLowerCase().replace(/ +/g, '-');\n",
                  "lib/draft.js": "// unused\n"},
        "command": "node test.js",
        "expect": [("untracked", "lib/slug.js", "commit")],
    },
    {
        "name": "node-generated-file",
        "lang": "Node.js",
        "story": "Tests import a file produced by a build step that a fresh clone never ran.",
        "needs": ["node"],
        "gitignore": "dist/\n",
        "tracked": {"package.json": '{"name": "bench", "version": "2.3.0", "private": true}\n',
                    "test.js": "const assert = require('assert');\n"
                               "assert.strictEqual(require('./dist/version.js'), '2.3.0');\n"},
        "local": {"dist/version.js": "module.exports = '2.3.0';\n", "dist/other.js": "\n"},
        "command": "node test.js",
        "expect": [("ignored", "dist/version.js", "build")],
    },
    {
        "name": "rust-include-str-ignored-asset",
        "lang": "Rust",
        "story": "`include_str!` embeds an asset that is git-ignored, so a fresh clone does not compile.",
        "needs": ["cargo"],
        "gitignore": "/target\n/assets/*.local.txt\n",
        "tracked": {"Cargo.toml": '[package]\nname = "bench"\nversion = "0.1.0"\nedition = "2021"\n',
                    "src/main.rs": 'const BANNER: &str = include_str!("../assets/banner.local.txt");\n'
                                   'fn main() { assert!(BANNER.starts_with("hi")); }\n'},
        "local": {"assets/banner.local.txt": "hi there\n", "assets/other.local.txt": "x\n"},
        "command": "cargo run --quiet --offline",
        "exclude": ["target"],
        "expect": [("ignored", "assets/banner.local.txt", "copy")],
    },
    {
        "name": "dotnet-appsettings-local",
        "lang": ".NET",
        "story": "The app reads an ignored `appsettings.Local.json` that only exists on one machine.",
        "needs": ["dotnet"],
        "gitignore": "bin/\nobj/\nappsettings.Local.json\n",
        "tracked": {"bench.csproj": '<Project Sdk="Microsoft.NET.Sdk">\n  <PropertyGroup>\n'
                                    '    <OutputType>Exe</OutputType>\n    <TargetFramework>net10.0</TargetFramework>\n'
                                    '    <ImplicitUsings>enable</ImplicitUsings>\n  </PropertyGroup>\n</Project>\n',
                    "Program.cs": 'var text = File.ReadAllText("appsettings.Local.json");\n'
                                  'if (!text.Contains("ConnectionString")) return 1;\nConsole.WriteLine("ok");\nreturn 0;\n'},
        "local": {"appsettings.Local.json": '{"ConnectionString": "Server=localhost"}'},
        "command": "dotnet run --nologo",
        "exclude": ["bin", "obj"],
        "timeout": 300,
        "expect": [("ignored", "appsettings.Local.json", "copy")],
    },
    {
        "name": "java-local-properties",
        "lang": "Java",
        "story": "The build reads `local.properties` (as Android projects do for the SDK path), which is ignored.",
        "needs": ["javac", "java"],
        "gitignore": "*.class\nlocal.properties\n",
        "tracked": {"Main.java": "import java.io.*; import java.util.*;\n"
                                 "public class Main { public static void main(String[] a) throws Exception {\n"
                                 "  Properties p = new Properties(); p.load(new FileReader(\"local.properties\"));\n"
                                 "  if (p.getProperty(\"sdk.dir\") == null) System.exit(1); } }\n"},
        "local": {"local.properties": "sdk.dir=/opt/sdk\n"},
        "command": "javac --release 8 Main.java && java -cp . Main",
        "expect": [("ignored", "local.properties", "copy")],
    },
    {
        "name": "absolute-path-in-copied-config",
        "lang": "Python",
        "story": "A local config is needed and also hard-codes this checkout's absolute path.",
        "needs": [],
        "gitignore": "local.cfg\n",
        "tracked": {"check.py": "import pathlib, sys\nsys.exit(0 if pathlib.Path('local.cfg').exists() else 1)\n"},
        "local": {"local.cfg": "root = {REPO}\n"},
        "command": f"{PY} check.py",
        "expect": [("ignored", "local.cfg", "copy")],
        "expect_absolute": ["local.cfg"],
    },
    {
        "name": "or-dependency",
        "lang": "Python",
        "story": "Either of two local config files satisfies the test: both are reported as replaceable.",
        "needs": [],
        "gitignore": "*.ini\n",
        "tracked": {"check.py": "import pathlib, sys\n"
                                "sys.exit(0 if pathlib.Path('dev.ini').exists() or pathlib.Path('ci.ini').exists() else 1)\n"},
        "local": {"dev.ini": "a", "ci.ini": "b", "other.ini": "c"},
        "command": f"{PY} check.py",
        "expect_one_of": [("ignored", "dev.ini", "copy"), ("ignored", "ci.ini", "copy")],
    },
]


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=bench", "-c", "user.email=bench@example.invalid",
                    "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
                   cwd=repo, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def build(sc: dict, root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    for rel, text in {".gitignore": sc["gitignore"], **sc["tracked"]}.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8", newline="\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    for rel, text in sc["local"].items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text.replace("{REPO}", str(repo)), encoding="utf-8", newline="\n")
    return repo


def run(sc: dict) -> dict:
    missing = [tool for tool in sc["needs"] if not shutil.which(tool)]
    if missing:
        return {"name": sc["name"], "lang": sc["lang"], "outcome": "skipped", "reason": f"missing {', '.join(missing)}"}
    root = Path(tempfile.mkdtemp(prefix="cp-bench-"))
    saved = {k: os.environ.get(k) for k in sc.get("env", {})}
    os.environ.update(sc.get("env", {}))
    try:
        repo = build(sc, root)
        start = time.monotonic()
        result = analyze(repo, Options(command=sc["command"], env_names=sc.get("env_names", []),
                                       excludes=sc.get("exclude", []), timeout=sc.get("timeout", 120)))
        elapsed = time.monotonic() - start
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        remove_tree(root)
    found = [(c["kind"], c["path"], c.get("fix")) for c in result.causes]
    if "expect_one_of" in sc:
        ok = len(found) == 1 and found[0] in sc["expect_one_of"] and result.alternative
    else:
        ok = sorted(found) == sorted(sc["expect"])
    if "expect_absolute" in sc:
        ok = ok and result.absolute_paths == sc["expect_absolute"]
    return {"name": sc["name"], "lang": sc["lang"], "story": sc["story"],
            "outcome": "pass" if ok and result.status == "broken" and result.confirmed else "fail",
            "status": result.status, "confirmed": result.confirmed, "found": found,
            "fixes": result.fixes, "experiments": len(result.experiments), "seconds": round(elapsed, 1),
            "message": result.message}


def markdown(rows: list[dict]) -> str:
    out = [f"# CloneParity {__version__} benchmark", "",
           f"{platform.system()} {platform.release()}, Python {platform.python_version()}, "
           f"{time.strftime('%Y-%m-%d')}", "",
           "| Scenario | Language | Outcome | Causes found (fix) | Experiments | Time |", "|---|---|---|---|---|---|"]
    for r in rows:
        if r["outcome"] == "skipped":
            out.append(f"| {r['name']} | {r['lang']} | skipped ({r['reason']}) | | | |")
            continue
        causes = ", ".join(f"`{p}` ({f})" for _, p, f in r["found"]) or "none"
        out.append(f"| {r['name']} | {r['lang']} | {r['outcome']} | {causes} | {r['experiments']} | {r['seconds']} s |")
    return "\n".join(out) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", action="append", default=[])
    ap.add_argument("--markdown")
    ap.add_argument("--json")
    args = ap.parse_args()
    rows = []
    for sc in SCENARIOS:
        if args.only and sc["name"] not in args.only:
            continue
        row = run(sc)
        rows.append(row)
        print(f"{row['outcome']:7} {sc['name']}: " + (row.get("reason") or f"{row['status']} {row['found']} "
              f"{row['experiments']} exp {row['seconds']} s"), flush=True)
    if args.markdown:
        Path(args.markdown).write_text(markdown(rows), encoding="utf-8")
    if args.json:
        Path(args.json).write_text(json.dumps(rows, indent=1), encoding="utf-8")
    return 0 if all(r["outcome"] != "fail" for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
