"""JSON and Markdown reports."""

from __future__ import annotations

import json
from dataclasses import asdict

from .engine import BASELINE_FAILED, BROKEN, INCONCLUSIVE, PARITY, Result

TITLES = {
    PARITY: "Parity OK",
    BROKEN: "Fresh clone is broken",
    INCONCLUSIVE: "Inconclusive",
    BASELINE_FAILED: "Baseline fails",
}


def to_dict(result: Result) -> dict:
    data = asdict(result)
    data["tool"] = "cloneparity"
    data["exit_code"] = result.exit_code
    return data


def to_json(result: Result) -> str:
    return json.dumps(to_dict(result), indent=2, ensure_ascii=False)


def _cmd(command) -> str:
    return command if isinstance(command, str) else " ".join(command)


def to_markdown(result: Result) -> str:
    lines = [
        f"# CloneParity report: {TITLES[result.status]}",
        "",
        f"- **Repository:** `{result.repo}`",
        f"- **Commit:** `{result.commit}`",
        f"- **Command:** `{_cmd(result.command)}`",
        f"- **Status:** `{result.status}` (exit code {result.exit_code})",
        f"- **Experiments:** {len(result.experiments)}",
        f"- **CloneParity:** {result.version}",
        "",
        result.message,
        "",
    ]
    if result.causes:
        lines += ["## Required ignored paths", ""]
        lines += [f"- `{c}`" for c in result.causes]
        lines += [
            "",
            f"Verification: **{'confirmed' if result.confirmed else 'not reproducible'}**.",
            "",
            "Each of these paths exists only in your working tree. Commit it, generate it in a "
            "setup step, or document it (for example with a `.example` template).",
            "",
        ]
    if result.warnings:
        lines += ["## Warnings", ""] + [f"- {w}" for w in result.warnings] + [""]
    lines += [
        "## Candidates",
        "",
        f"- Tested ignored paths: {len(result.candidates)}",
        f"- Protected secrets (never copied): {len(result.skipped_secrets)}",
        f"- Excluded caches: {len(result.excluded)}",
        "",
    ]
    if result.skipped_secrets:
        lines += [f"  - secret: `{s}`" for s in result.skipped_secrets] + [""]
    lines += [
        "## Experiments",
        "",
        "| # | Experiment | Files | Result | Exit | Time (s) |",
        "|---|------------|------:|--------|-----:|---------:|",
    ]
    for e in result.experiments:
        verdict = "pass" if e.passed else ("timeout" if e.timed_out else "fail")
        code = "" if e.returncode is None else str(e.returncode)
        lines.append(
            f"| {e.id} | {e.label} | {len(e.included)} | {verdict} | {code} | {e.duration:.2f} |"
        )
    lines.append("")
    return "\n".join(lines)
