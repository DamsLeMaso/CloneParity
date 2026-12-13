"""Reproducible demo: a repository whose tests need two of three git-ignored files.

    python examples/demo.py            # prints the Markdown report
    python examples/demo.py --out docs # also writes demo-report.md / .json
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
from cloneparity.report import to_json, to_markdown  # noqa: E402

TEST_SCRIPT = """\
import pathlib, sys
needed = ["local/a.txt", "local/b.txt"]
missing = [p for p in needed if not pathlib.Path(p).exists()]
if missing:
    print("FAILED, missing:", ", ".join(missing))
    sys.exit(1)
print("all tests passed")
"""


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=Demo", "-c", "user.email=demo@example.invalid",
                    "-c", "commit.gpgsign=false", *args],
                   cwd=repo, check=True, stdout=subprocess.DEVNULL)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", help="directory for demo-report.md and demo-report.json")
    args = parser.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="cloneparity-demo-"))
    repo = tmp / "demo-project"
    try:
        repo.mkdir()
        git(repo, "init", "-q")
        (repo / ".gitignore").write_text("local/\n", encoding="utf-8")
        (repo / "run_tests.py").write_text(TEST_SCRIPT, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "demo project")
        (repo / "local").mkdir()
        for name in ("a.txt", "b.txt", "noise.txt"):
            (repo / "local" / name).write_text(f"local file {name}\n", encoding="utf-8")

        result = analyze(repo, Options(command=[sys.executable, "run_tests.py"],
                                       log=stderr_logger))
        # Portable, anonymous paths in the published report.
        result.repo = "<tmp>/demo-project"
        result.command = ["python", "run_tests.py"]
        markdown = to_markdown(result)
        print(markdown)
        if args.out:
            out = Path(args.out)
            out.mkdir(parents=True, exist_ok=True)
            (out / "demo-report.md").write_text(markdown, encoding="utf-8")
            (out / "demo-report.json").write_text(to_json(result) + "\n", encoding="utf-8")
        ok = result.causes == ["local/a.txt", "local/b.txt"] and result.confirmed
        return 0 if ok else 1
    finally:
        remove_tree(tmp)


if __name__ == "__main__":
    sys.exit(main())
