"""Render docs/demo.svg from a real run of the command line on the demo project.

    python examples/demo_svg.py

The SVG shows the command, its progress log and its report as printed. The
temporary path is shown as ~/demo-project; timings vary from run to run.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "examples"))

from cloneparity.gitutil import remove_tree  # noqa: E402
from demo import make_repo  # noqa: E402

COMMAND = ["cloneparity", "check", "--", "python", "-B", "run_tests.py"]
LINE, CHAR, PAD = 20, 8.4, 16


def run() -> list[str]:
    tmp = Path(tempfile.mkdtemp(prefix="cloneparity-svg-"))
    try:
        repo = tmp / "demo-project"
        make_repo(repo)
        env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONUTF8": "1"}
        out = subprocess.run([sys.executable, "-m", *COMMAND[:3], sys.executable, *COMMAND[4:]],
                             cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8")
        if out.returncode != 1:
            raise SystemExit(f"unexpected exit code {out.returncode}:\n{out.stdout}{out.stderr}")
        log = out.stderr.replace(str(repo), "~/demo-project").replace(sys.executable, "python")
        report = out.stdout.replace(sys.executable, "python").strip("\n")
        return ["$ " + " ".join(COMMAND), *log.rstrip("\n").splitlines(), "", *report.splitlines()]
    finally:
        remove_tree(tmp)


def colour(line: str) -> str:
    if line.startswith("$ "):
        return "#8bd5ca"
    if line.startswith(("BROKEN", "BASELINE_FAILED")):
        return "#f5a97f"
    if line.startswith("[") and " PASS " in line:
        return "#a6da95"
    if line.startswith("[") and " FAIL " in line:
        return "#ed8796"
    if line.startswith(("required:", "breaking:", "suggested fixes", "output of")):
        return "#a6adc8"
    return "#e6e6e6"


def svg(lines: list[str]) -> str:
    wrapped: list[str] = []
    for line in lines:
        while len(line) > 96:
            cut = line.rfind(" ", 0, 96)
            cut = cut if cut > 40 else 96
            wrapped.append(line[:cut])
            line = "  " + line[cut:].lstrip()
        wrapped.append(line)
    width = int(96 * CHAR + 2 * PAD)
    height = int(len(wrapped) * LINE + 2 * PAD + 24)
    rows = [f'<text x="{PAD}" y="{PAD + 30 + i * LINE}" fill="{colour(t)}">{_keep_spaces(escape(t))}</text>'
            for i, t in enumerate(wrapped)]
    return "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="cloneparity check output">',
        f'<rect width="{width}" height="{height}" rx="8" fill="#1e1e2e"/>',
        *(f'<circle cx="{PAD + 6 + 18 * i}" cy="{PAD}" r="5" fill="{c}"/>'
          for i, c in enumerate(("#ed8796", "#eed49f", "#a6da95"))),
        '<g font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" font-size="13.5" '
        'xml:space="preserve" style="white-space:pre">',
        *rows,
        "</g>",
        "</svg>",
        "",
    ])


def _keep_spaces(text: str) -> str:
    # Some renderers ignore xml:space and white-space and collapse runs of spaces.
    return re.sub(r"  +", lambda m: "\u00a0" * len(m.group()), re.sub(r"^ ", "\u00a0", text))


def main() -> int:
    target = ROOT / "docs" / "demo.svg"
    target.write_text(svg(run()), encoding="utf-8", newline="\n")
    print(target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
