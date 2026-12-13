"""Reproducible demo of a project that only works on its author's machine.

The tests need an ignored fixture and a helper module that was never committed.
The working tree also holds unrelated ignored data and a ``.env`` file, which
CloneParity withholds and never copies.

    python examples/demo.py            # prints the Markdown report
    python examples/demo.py --out docs # also writes demo-report.{md,json,html}
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cloneparity.engine import Options, analyze, stderr_logger  # noqa: E402
from cloneparity.gitutil import remove_tree  # noqa: E402
from cloneparity.report import to_html, to_json, to_markdown  # noqa: E402

TEST_SCRIPT = """\
import json, pathlib, sys
try:
    import testutil                      # never committed
except ImportError as exc:
    print("FAILED:", exc); sys.exit(1)
path = pathlib.Path("fixtures/users.json")  # git-ignored
if not path.exists():
    print("FAILED: missing", path); sys.exit(1)
assert testutil.count(json.loads(path.read_text())) == 2
print("all tests passed")
"""

LOCAL = {
    "testutil.py": "def count(items):\n    return len(items)\n",
    "fixtures/users.json": '[{"name": "ada"}, {"name": "linus"}]\n',
    "fixtures/orders.json": "[]\n",
    "fixtures/cache/blob.bin": "x" * 2048,
    "build/out.log": "old build output\n",
    ".env": "DATABASE_URL=postgres://demo:not-a-real-password@localhost/demo\n",
}


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=Demo", "-c", "user.email=demo@example.invalid",
                    "-c", "commit.gpgsign=false", *args],
                   cwd=repo, check=True, stdout=subprocess.DEVNULL)


def make_repo(repo: Path) -> None:
    """Commit the test script, then add the local files a fresh clone lacks."""
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / ".gitignore").write_text("fixtures/\nbuild/\n.env\n__pycache__/\n", encoding="utf-8")
    (repo / "run_tests.py").write_text(TEST_SCRIPT, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "demo project")
    for rel, content in LOCAL.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", help="directory for demo-report.md, .json and .html")
    args = parser.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="cloneparity-demo-"))
    repo = tmp / "demo-project"
    try:
        make_repo(repo)
        result = analyze(repo, Options(command=[sys.executable, "-B", "run_tests.py"], log=stderr_logger))
        # Portable, anonymous values in the published report.
        result.repo = "<tmp>/demo-project"
        result.command = ["python", "-B", "run_tests.py"]
        markdown = to_markdown(result)
        print(markdown)
        if args.out:
            out = Path(args.out)
            out.mkdir(parents=True, exist_ok=True)
            (out / "demo-report.md").write_text(markdown, encoding="utf-8")
            (out / "demo-report.json").write_text(to_json(result) + "\n", encoding="utf-8")
            (out / "demo-report.html").write_text(to_html(result), encoding="utf-8")
        found = sorted(c["path"] for c in result.causes)
        ok = found == ["fixtures/users.json", "testutil.py"] and result.confirmed and ".env" in result.withheld
        if not ok:
            print(f"unexpected demo result: {found}, confirmed={result.confirmed}", file=sys.stderr)
        return 0 if ok else 1
    finally:
        remove_tree(tmp)


if __name__ == "__main__":
    sys.exit(main())
