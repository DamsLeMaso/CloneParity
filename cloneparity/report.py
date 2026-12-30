"""JSON, Markdown and self-contained HTML reports.

Every report goes through ``to_dict``, which redacts secret-looking values
and replaces the home directory with ``~``: no other code path writes them.
"""

from __future__ import annotations

import html
import json
import os
import re
import stat
from dataclasses import asdict
from pathlib import Path

from .engine import BASELINE_FAILED, BROKEN, INCONCLUSIVE, INTERRUPTED, PARITY, Result
from .recommend import suspect_link
from .secretscan import redact, secret_env_values

TITLES = {
    PARITY: "Parity OK",
    BROKEN: "Fresh clone is broken",
    INCONCLUSIVE: "Inconclusive",
    BASELINE_FAILED: "Baseline fails",
    INTERRUPTED: "Interrupted",
}


def _home_variants() -> list[str]:
    home = str(Path.home())
    # Also as printed in an escaped string, e.g. a Node.js error object.
    variants = {home, home.replace("\\", "/"), home.replace("\\", "\\\\")}
    return sorted((v for v in variants if len(v) > 3), key=len, reverse=True)


def _sanitize(value, secrets, homes, include_output):
    if isinstance(value, dict):
        return {k: _sanitize(v, secrets, homes, include_output) for k, v in value.items()
                if include_output or k != "output_tail"}
    if isinstance(value, list):
        return [_sanitize(v, secrets, homes, include_output) for v in value]
    if isinstance(value, str):
        text = redact(value, secrets)
        for home in homes:
            # Not inside a longer name (`/home/a` in `/home/ab` or `/home/a.b`),
            # but at the end of a sentence; any case on Windows.
            text = re.sub(re.escape(home) + r"(?![\w-]|\.[\w-])", "~", text,
                          flags=re.IGNORECASE if os.name == "nt" else 0)
        return text
    return value


def clean_text(text: str) -> str:
    """A message shown outside a report (MCP error or progress): same redaction."""
    return _sanitize(text, secret_env_values(), _home_variants(), True)


def to_dict(result: Result, include_output: bool = True) -> dict:
    data = asdict(result)
    data["tool"] = "cloneparity"
    data["exit_code"] = result.exit_code
    return _sanitize(data, secret_env_values(), _home_variants(), include_output)


def to_json(result: Result, include_output: bool = True) -> str:
    return json.dumps(to_dict(result, include_output), indent=2, ensure_ascii=False)


FIX_LABELS = (("worktreeinclude", ".worktreeinclude"), ("setup", "setup"), ("commit", "commit"),
              ("env", "env (document or set)"), ("cleanup", "cleanup"))


def _groups(d: dict) -> list[tuple[str, list[dict]]]:
    """Causes split into needed items and items that break the command."""
    needed = [c for c in d["causes"] if c.get("effect") != "breaks"]
    breaking = [c for c in d["causes"] if c.get("effect") == "breaks"]
    return [(t, g) for t, g in (("Required local items", needed),
                                ("Local items that break the command", breaking)) if g]


def to_text(result: Result, max_items: int = 12, output_lines: int = 8) -> str:
    """Short plain-text summary for terminals and AI agents: verdict, required
    items, fixes, warnings and the end of the failing output. Redacted like
    every other report."""
    d = to_dict(result, include_output=output_lines > 0)
    head = d["status"].upper() + (" (confirmed)" if d["causes"] and d["confirmed"] else "")
    lines = [f"{head}: {d['message']}"]
    for title, group in _groups(d):
        lines.append("breaking:" if title.endswith("command") else "required:")
        for c in group[:max_items]:
            extra = ", replaceable" if c.get("replaceable") else ""
            lines.append(f"  {c['kind']} {c['path']} [fix: {c.get('fix', '?')}{extra}]")
        if len(group) > max_items:
            lines.append(f"  ... {len(group) - max_items} more")
    if d["suspects"]:
        lines.append("suspected (withheld, not tested):")
        for s in d["suspects"][:max_items]:
            lines.append(f"  {s['path']}{suspect_link(s)} (from the output of experiment {s['experiment']})")
            lines.append(f"    {s['recommendation']}")
        if len(d["suspects"]) > max_items:
            lines.append(f"  ... {len(d['suspects']) - max_items} more")
    fixes = d.get("fixes") or {}
    if fixes:
        lines.append("suggested fixes (hints, not verified):")
        for key, label in FIX_LABELS:
            for item in fixes.get(key, []):
                lines.append(f"  {label}: {item}")
    for w in d["warnings"]:
        lines.append(f"warning: {w}")
    if output_lines and d["status"] in (BROKEN, BASELINE_FAILED, INCONCLUSIVE):
        failing = next((e for e in d["experiments"] if not e["passed"] and e.get("output_tail")), None)
        if failing:
            tail = excerpt(failing["output_tail"].splitlines(), output_lines)
            lines.append(f"output of experiment {failing['id']} ({failing['label']}), last lines:")
            lines += [f"  | {t}" for t in tail]
    lines.append(f"{len(d['experiments'])} experiment(s), {d['duration']:.1f} s, exit code {d['exit_code']}")
    return "\n".join(lines)


_NODE_FRAME = re.compile(r"\s*at (?:.*[(\s])?(\S+):\d+:\d+\)?(?: \{)?$")
_NODE_SOURCE = re.compile(r"node:\S+:\d+$")
_NODE_DETAILS = re.compile(r"\s*(?:errno: |code: '(?:ENOENT|(?:ERR_)?MODULE_NOT_FOUND)')")
# Printed whatever the outcome: npm's opinion on its configuration, the counters of `node --test`.
_NOISE = re.compile(r"npm warn |\u2139 (?:tests|suites|pass|fail|cancelled|skipped|todo|duration_ms) [\d.]+$", re.I)
# `<temp>/cp-ab12cd34/x001/`: the checkout, which means nothing to the reader.
_CHECKOUT = r"cp-[a-z0-9_]{8}[\\/]+x\d{3,}[\\/]+"
_CHECKOUT_PATH = re.compile(rf"""(?<=['"])[^'"\n]*?{_CHECKOUT}|[^\s'"(]*?{_CHECKOUT}""")


def excerpt(lines: list[str], count: int) -> list[str]:
    """The end of a failing output, for a reader: without the internals that
    Node.js prints after the message, and with paths relative to the checkout.
    Of each stack, only the first line in the project's own code is kept."""
    lines = [_CHECKOUT_PATH.sub("", line) for line in lines if line.strip()]
    lines = [line for line in lines if not _NOISE.match(line)] or lines
    if not any(_NODE_FRAME.match(line) for line in lines):
        return lines[-count:]
    kept, i, own = [], 0, False
    while i < len(lines):
        line, frame = lines[i], _NODE_FRAME.match(lines[i])
        i += 1
        if frame:
            if not own and not re.search(r"node:|node_modules", frame[1]):
                own = True
                kept.append(line.removesuffix(" {"))
            if line.endswith(" {"):  # the properties of the error, closed at a smaller indent
                indent = len(line) - len(line.lstrip())
                end = next((n for n in range(i, len(lines)) if lines[n].strip() == "}"
                            and len(lines[n]) - 1 < indent), None)
                if end is not None and any(_NODE_DETAILS.match(t) for t in lines[i:end]):
                    i = end + 1  # they repeat the message
            continue
        own = False
        if _NODE_SOURCE.match(line):  # source of Node.js itself, up to its ^ marker
            i = next((n + 1 for n in range(i, min(i + 4, len(lines))) if not lines[n].strip(" \t^")), i)
        elif not re.match(r"Node\.js v\d", line):
            kept.append(line)
    return (kept or lines)[-count:]


def _cmd(command) -> str:
    if command is None:
        return ""
    return command if isinstance(command, str) else " ".join(command)


def _verdict(e: dict) -> str:
    if e["passed"]:
        return "pass"
    if e["timed_out"]:
        return "timeout"
    if e["error"]:
        return "error"
    return "setup failed" if e["phase"] == "setup" else "fail"


def _md(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def to_markdown(result: Result, include_output: bool = True) -> str:
    d = to_dict(result, include_output)
    lines = [
        f"# CloneParity: {TITLES[d['status']]}",
        "",
        f"- **Repository:** `{d['repo']}` at `{d['commit'][:12]}`",
        f"- **Command:** `{_cmd(d['command'])}`" + (f" (setup: `{_cmd(d['setup'])}`)" if d["setup"] else ""),
        f"- **Status:** `{d['status']}` (exit code {d['exit_code']}), "
        f"{len(d['experiments'])} experiments, {d['duration']:.1f} s",
        f"- **Environment:** CloneParity {d['version']}, Python {d['environment'].get('python', '?')}, "
        f"{d['environment'].get('git', 'git ?')}, {d['environment'].get('platform', '?')}, "
        f"layout `{d['environment'].get('layout', '?')}`",
        "",
        d["message"],
        "",
    ]
    if d["causes"]:
        for title, group in _groups(d):
            lines += [f"## {title}", "", "| Kind | Item | Suggested fix |", "|------|------|---------------|"]
            lines += [f"| {c['kind']} | `{_md(c['path'])}` | {_md(c['recommendation'])} |" for c in group]
            lines.append("")
        lines += [f"- **Verification:** {'confirmed' if d['confirmed'] else 'NOT confirmed (flaky?)'}",
                  f"- **Minimality:** {d['minimality']}"]
        if d["alternative"] is not None:
            lines.append("- **Alternative sources:** " + (
                "yes, the other candidates also make it pass (OR dependency)" if d["alternative"]
                else "none: the other candidates alone do not make it pass"))
        fixes = d.get("fixes") or {}
        if fixes:
            lines += ["", "## Fix it", ""]
            if fixes.get("worktreeinclude"):
                lines += ["`.worktreeinclude` (copied into new worktrees by Claude Code, the Codex app, Conductor...):",
                          "", "```gitignore", *fixes["worktreeinclude"], "```", ""]
            if fixes.get("setup"):
                lines += ["Setup steps (setup script, CI, `--setup`):", "", "```sh", *fixes["setup"], "```", ""]
            if fixes.get("commit"):
                lines += ["Commit:", "", "```sh", *fixes["commit"], "```", ""]
            if fixes.get("cleanup"):
                lines += ["Clean up (review first; `git clean -n` previews):", "", "```sh", *fixes["cleanup"], "```", ""]
            if fixes.get("env"):
                lines += ["Environment variables to document or set: " + ", ".join(f"`{n}`" for n in fixes["env"]), ""]
        lines += ["", "Suggested fixes are hints based on the item's kind and name, not verified diagnoses.", ""]
    if d["suspects"]:
        lines += ["## Suspected files (withheld, not tested)", "", "| File | Named in experiment | Suggested fix |",
                  "|------|--------------------:|---------------|"]
        lines += [f"| `{_md(s['path'])}`{suspect_link(s)} | {s['experiment']} | {_md(s['recommendation'])} |" for s in d["suspects"]]
        lines.append("")
    if d["warnings"]:
        lines += ["## Warnings", ""] + [f"- {w}" for w in d["warnings"]] + [""]
    kinds: dict[str, int] = {}
    for c in d["candidates"]:
        kinds[c["kind"]] = kinds.get(c["kind"], 0) + 1
    lines += ["## Local state", "",
              "- Candidates: " + (", ".join(f"{n} {k}" for k, n in sorted(kinds.items())) or "none"),
              f"- Withheld as secrets (never copied): {len(d['withheld'])}",
              f"- Links pointing outside the repository (not copied): {len(d['external_links'])}",
              f"- Unreadable: {len(d['unreadable'])}",
              f"- Excluded caches: {len(d['excluded'])}", ""]
    for rel, reason in d["withheld"].items():
        lines.append(f"  - withheld `{rel}`: {reason}")
    for rel in d["external_links"]:
        lines.append(f"  - external link `{rel}`")
    for rel, err in d["unreadable"].items():
        lines.append(f"  - unreadable `{rel}`: {err}")
    lines += ["", "## Experiments", "",
              "| # | Experiment | Items | Result | Exit | Time (s) |",
              "|---|------------|------:|--------|-----:|---------:|"]
    for e in d["experiments"]:
        code = "" if e["returncode"] is None else str(e["returncode"])
        dur = "cached" if e["cached"] else f"{e['duration']:.2f}"
        lines.append(f"| {e['id']} | {_md(e['label'])} | {len(e['included'])} | {_verdict(e)} | {code} | {dur} |")
    lines.append("")
    return "\n".join(lines)


_CSS = """
body{font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;max-width:980px;margin:2rem auto;padding:0 1rem;color:#1b1f24}
h1{font-size:1.5rem}h2{font-size:1.15rem;margin-top:2rem;border-bottom:1px solid #d0d7de;padding-bottom:.3rem}
code{font:13px ui-monospace,Consolas,monospace;background:#f3f4f6;padding:.1rem .3rem;border-radius:4px}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{border:1px solid #d0d7de;padding:.35rem .5rem;text-align:left;vertical-align:top}
th{background:#f6f8fa}.badge{display:inline-block;padding:.15rem .6rem;border-radius:999px;font-weight:600}
.parity{background:#dafbe1;color:#116329}.broken{background:#ffebe9;color:#a40e26}.inconclusive,.interrupted{background:#fff8c5;color:#7d4e00}
.baseline_failed{background:#eaeef2;color:#424a53}.pass{color:#116329}.fail{color:#a40e26}
details pre{white-space:pre-wrap;background:#f6f8fa;padding:.5rem;border-radius:6px;font-size:12px}
@media (prefers-color-scheme:dark){body{background:#0d1117;color:#e6edf3}code,th,details pre{background:#161b22}th,td{border-color:#30363d}}
"""


def to_html(result: Result, include_output: bool = True) -> str:
    d = to_dict(result, include_output)
    e = html.escape
    out = ["<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>",
           "<meta name='viewport' content='width=device-width,initial-scale=1'>",
           f"<title>CloneParity: {e(TITLES[d['status']])}</title><style>{_CSS}</style></head><body>",
           f"<h1>CloneParity <span class='badge {e(d['status'])}'>{e(TITLES[d['status']])}</span></h1>",
           f"<p>{e(d['message'])}</p><table>",
           f"<tr><th>Repository</th><td><code>{e(d['repo'])}</code> at <code>{e(d['commit'][:12])}</code></td></tr>",
           f"<tr><th>Command</th><td><code>{e(_cmd(d['command']))}</code></td></tr>"]
    if d["setup"]:
        out.append(f"<tr><th>Setup</th><td><code>{e(_cmd(d['setup']))}</code></td></tr>")
    env = d["environment"]
    out.append(f"<tr><th>Run</th><td>exit code {d['exit_code']}, {len(d['experiments'])} experiments, "
               f"{d['duration']:.1f} s; CloneParity {e(d['version'])}, Python {e(env.get('python', '?'))}, "
               f"{e(env.get('git', '?'))}, {e(env.get('platform', '?'))}</td></tr></table>")
    if d["causes"]:
        for title, group in _groups(d):
            out.append(f"<h2>{title}</h2><table><tr><th>Kind</th><th>Item</th><th>Suggested fix</th></tr>")
            for c in group:
                out.append(f"<tr><td>{e(c['kind'])}</td><td><code>{e(c['path'])}</code></td>"
                           f"<td>{e(c['recommendation'])}</td></tr>")
            out.append("</table>")
        out.append(f"<p><b>Verification:</b> {'confirmed' if d['confirmed'] else 'NOT confirmed (flaky?)'}. "
                   f"<b>Minimality:</b> {e(d['minimality'])}</p>")
        if d["alternative"] is not None:
            out.append("<p><b>Alternative sources:</b> " + (
                "yes, the other candidates also make it pass (OR dependency)." if d["alternative"]
                else "none found.") + "</p>")
        fixes = d.get("fixes") or {}
        for key, label in FIX_LABELS:
            if fixes.get(key):
                out.append(f"<p><b>{e(label)}</b></p><pre>" + e("\n".join(fixes[key])) + "</pre>")
        out.append("<p><i>Suggested fixes are hints based on the item's kind and name, not verified diagnoses.</i></p>")
    if d["suspects"]:
        out.append("<h2>Suspected files (withheld, not tested)</h2><table><tr><th>File</th>"
                   "<th>Named in experiment</th><th>Suggested fix</th></tr>")
        for s in d["suspects"]:
            out.append(f"<tr><td><code>{e(s['path'])}</code>{e(suspect_link(s))}</td><td>{s['experiment']}</td>"
                       f"<td>{e(s['recommendation'])}</td></tr>")
        out.append("</table>")
    if d["warnings"]:
        out.append("<h2>Warnings</h2><ul>" + "".join(f"<li>{e(w)}</li>" for w in d["warnings"]) + "</ul>")
    out.append("<h2>Not copied</h2><ul>")
    for rel, reason in d["withheld"].items():
        out.append(f"<li>withheld <code>{e(rel)}</code>: {e(reason)}</li>")
    for rel in d["external_links"]:
        out.append(f"<li>external link <code>{e(rel)}</code></li>")
    for rel, err in d["unreadable"].items():
        out.append(f"<li>unreadable <code>{e(rel)}</code>: {e(err)}</li>")
    out.append(f"<li>{len(d['excluded'])} excluded cache path(s)</li></ul>")
    out.append("<h2>Experiments</h2><table><tr><th>#</th><th>Experiment</th><th>Items</th>"
               "<th>Result</th><th>Exit</th><th>Time (s)</th></tr>")
    for x in d["experiments"]:
        verdict = _verdict(x)
        cls = "pass" if x["passed"] else "fail"
        items = "".join(f"<br><code>{e(i)}</code>" for i in x["included"][:20])
        if len(x["included"]) > 20:
            items += f"<br>... {len(x['included']) - 20} more"
        tail = x.get("output_tail") or ""
        detail = f"<details><summary>output</summary><pre>{e(tail)}</pre></details>" if tail else ""
        code = "" if x["returncode"] is None else x["returncode"]
        dur = "cached" if x["cached"] else f"{x['duration']:.2f}"
        out.append(f"<tr><td>{x['id']}</td><td>{e(x['label'])}{detail}</td><td>{len(x['included'])}{items}</td>"
                   f"<td class='{cls}'>{e(verdict)}</td><td>{code}</td><td>{dur}</td></tr>")
    out.append("</table></body></html>\n")
    return "\n".join(out)


def _write_report(target: Path, text: str) -> None:
    if target.parent and not target.parent.exists():
        os.makedirs(target.parent, exist_ok=True)
    try:
        before = target.lstat()
    except FileNotFoundError:
        before = None
    if before is not None:
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                or getattr(before, "st_file_attributes", 0) & 0x400):
            raise OSError(f"refusing to write report to unsafe path: {target}")
        flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    else:
        flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL
                 | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    fd = os.open(target, flags, 0o666)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise OSError(f"refusing to write report to unsafe path: {target}")
        if before is not None and (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise OSError(f"report path changed while writing: {target}")
        os.ftruncate(fd, 0)
        data = memoryview(text.encode("utf-8"))
        while data:
            written = os.write(fd, data)
            if written <= 0:
                raise OSError(f"could not write report: {target}")
            data = data[written:]
        after = os.fstat(fd)
        if after.st_size != len(text.encode("utf-8")):
            raise OSError(f"could not write complete report: {target}")
    finally:
        os.close(fd)


def write_reports(result: Result, json_path=None, markdown_path=None, html_path=None,
                  include_output: bool = True) -> None:
    for path, render in ((json_path, lambda: to_json(result, include_output) + "\n"),
                         (markdown_path, lambda: to_markdown(result, include_output)),
                         (html_path, lambda: to_html(result, include_output))):
        if path:
            _write_report(Path(path), render())
