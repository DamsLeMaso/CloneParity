"""What a person sees in a terminal: one progress line, then a plain-language
result. Pipes, CI logs and agents keep the stable text of ``report.to_text``."""

from __future__ import annotations

import os
import re
import shutil
import textwrap

from .engine import BASELINE_FAILED, BROKEN, INCONCLUSIVE, INTERRUPTED, PARITY, Result
from .recommend import suspect_link
from .report import to_dict

VERIFIED = "Verified: the set passes on its own and every item is necessary."
HEADLINES = {
    PARITY: ("green", "A fresh clone works"),
    BROKEN: ("red", "A fresh clone does not behave like your folder"),
    INCONCLUSIVE: ("yellow", "No conclusion"),
    BASELINE_FAILED: ("yellow", "Your command fails even with your local files"),
    INTERRUPTED: ("yellow", "Interrupted"),
}
KINDS = {"ignored": "ignored by Git", "untracked": "never added to Git", "modified": "edited, not committed",
         "deleted": "deleted, not committed", "env": "environment variable", "mkdir": "folder missing from a clone"}
FIXES = {"commit": "commit it", "copy": "local file: copy it", "install": "install dependencies",
         "build": "build it", "mkdir": "create it", "env": "set it"}
STEPS = (("commit", "Add to Git, then commit"), ("worktreeinclude", "Local files: list them in .worktreeinclude"),
         ("setup", "Run in each new clone"), ("env", "Set or document these variables"), ("cleanup", "Clean up"))
PHASES = (("baseline", "ran it with your local files"), ("fresh", "ran it in a fresh clone"),
          ("reduce", "finding what matters"), ("refine", "finding what matters"), ("mixed", "finding what matters"),
          ("verify", "proving the result"), ("alternatives", "ruling out other explanations"))
COLOURS = {"red": "31;1", "green": "32;1", "yellow": "33;1", "bold": "1", "dim": "2"}
_ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|.)?", re.S)


def wanted(stream) -> bool:
    """A terminal, unless CLONEPARITY_SCREEN says otherwise (1 or 0)."""
    forced = os.environ.get("CLONEPARITY_SCREEN")
    if forced in ("0", "1"):
        return forced == "1"
    try:
        return stream.isatty() and os.environ.get("TERM") != "dumb"
    except (AttributeError, ValueError):
        return False


def _ansi(stream) -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.name != "nt" or not stream.isatty():
        return True
    try:  # older Windows consoles need to be told
        import ctypes
        import msvcrt
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        handle, mode = wintypes.HANDLE(msvcrt.get_osfhandle(stream.fileno())), wintypes.DWORD()
        return bool(kernel.GetConsoleMode(handle, ctypes.byref(mode))
                    and kernel.SetConsoleMode(handle, mode.value | 4))
    except (OSError, ValueError, AttributeError):
        return False


def _plain(text: str) -> str:
    """No control character of a file name or of the command reaches the terminal."""
    return "".join(ch if ch.isprintable() else " " for ch in _ESCAPES.sub("", text))


class Progress:
    """Replaces the log of runs with a single line that is updated in place."""

    def __init__(self, stream, clean=str):
        self.stream, self.clean, self.width = stream, clean, 0

    def __call__(self, message: str) -> None:
        run = re.match(r"\[ *(\d+)\] \S+ +(.*)", message, re.S)
        if run:
            phase = next((text for key, text in PHASES if run[2].startswith(key)), "")
            self._show(f"  {run[1]} run{'s' if run[1] != '1' else ''} done" + (f": {phase}" if phase else "") + " ...")
        elif message.startswith("CloneParity "):
            self._show("  Running your command in temporary clones ...")
        elif not message.startswith("candidates: "):
            self.close()
            self._write("  " + _plain(self.clean(message)) + "\n")

    def _show(self, text: str) -> None:
        text = text[:max(20, shutil.get_terminal_size().columns - 1)]
        self._write("\r" + text.ljust(self.width))
        self.width = len(text)

    def close(self) -> None:
        if self.width:
            self._write("\r" + " " * self.width + "\r")
            self.width = 0

    def _write(self, text: str) -> None:
        self.stream.write(text)
        self.stream.flush()


def render(result: Result, command: str, stream, output_lines: int = 8, fixing: bool = False,
           untouched: bool = True, max_items: int = 12) -> str:
    """The result for a person. ``command`` is what follows `cloneparity check`."""
    d = to_dict(result, include_output=output_lines > 0)
    ansi, width = _ansi(stream), min(100, max(40, shutil.get_terminal_size().columns))
    encoding = getattr(stream, "encoding", None) or "ascii"
    try:
        "✓✗".encode(encoding)
        good, bad = "✓", "✗"
    except (UnicodeEncodeError, LookupError):
        good, bad = "OK", "X"

    def paint(colour: str, text: str) -> str:
        return f"\x1b[{COLOURS[colour]}m{text}\x1b[0m" if ansi else text

    def wrap(text: str, indent: str = "  ") -> list[str]:
        return textwrap.wrap(_plain(text), width, initial_indent=indent, subsequent_indent=indent,
                             break_long_words=False, break_on_hyphens=False)

    needed = [c for c in d["causes"] if c.get("effect") != "breaks"]
    breaking = [c for c in d["causes"] if c.get("effect") == "breaks"]
    colour, title = HEADLINES[d["status"]]
    message = d["message"]
    if d["status"] == BROKEN and needed and not breaking:
        count = len(needed)
        title = f"A fresh clone fails: {count} thing{'s' if count > 1 else ''} it needs " \
                f"exist{'' if count > 1 else 's'} only on this computer"
        message = message.split("makes it pass. ", 1)[-1].replace(
            VERIFIED, "Proven: your command passes with " + ("these, and fails without any one of them." if count > 1 else
                                                             "this, and fails without it."))
    elif breaking and not needed:
        many = len(breaking) > 1
        title = f"Your folder holds {len(breaking)} thing{'s' if many else ''} that break{'' if many else 's'} your command"
    elif d["status"] == BROKEN and not d["causes"]:
        title = "A fresh clone fails"
    lines = ["", paint(colour, f"{good if d['status'] == PARITY else bad if d['status'] == BROKEN else '!'} {title}")]
    for heading, group in (("Missing from a fresh clone" if breaking else "", needed),
                           ("Breaks the command" if needed else "", breaking)):
        if not group:
            continue
        lines.append("")
        if heading:
            lines.append("  " + paint("bold", heading))
        shown = group[:max_items]
        rows = [(_plain(c["path"]), KINDS.get(c["kind"], c["kind"]), FIXES.get(c.get("fix"), "") if group is needed else "")
                for c in shown]
        first = min(48, max(len(r[0]) for r in rows))
        for (path, kind, fix), cause in zip(rows, shown):
            other = " (replaceable)" if cause.get("replaceable") else ""
            lines.append("    " + paint("bold", path.ljust(first)) + f"  {kind.ljust(27)}  {fix}{other}".rstrip())
        if len(group) > max_items:
            lines.append(f"    ... and {len(group) - max_items} more")
    lines += ["", *wrap(message)]
    if d["suspects"]:
        lines += ["", "  " + paint("bold", "Probably missing too (looks secret: never copied nor read, so not tested)")]
        for s in d["suspects"][:max_items]:
            lines.append("    " + _plain(s["path"] + suspect_link(s)))
            lines += wrap(s["recommendation"], "      ")
    if output_lines and d["status"] in (BROKEN, BASELINE_FAILED, INCONCLUSIVE):
        failing = next((e for e in d["experiments"] if not e["passed"] and e.get("output_tail")), None)
        tail = [t for t in (_plain(t) for t in failing["output_tail"].splitlines()) if t.strip()] if failing else []
        if tail:
            where = " in a fresh clone" if failing["label"].startswith("fresh") else ""
            lines += ["", "  " + paint("bold", f"The error{where}")]
            lines += ["    " + paint("dim", t) for t in tail[-output_lines:]]
    fixes = d.get("fixes") or {}
    if fixes and not fixing:
        lines += ["", "  " + paint("bold", "How to fix it") + " (suggestions)"]
        for key, label in STEPS:
            if fixes.get(key):
                lines.append(f"    {label}:")
                lines += ["      " + _plain(item) for item in fixes[key]]
        if d["confirmed"] and any(c.get("fix") in ("commit", "copy") for c in needed):
            lines += ["", "    To do it for you (stages and lists files, never commits):",
                      "      " + paint("bold", _plain(f"cloneparity check --fix {command}"))]
    for w in d["warnings"]:
        lines += ["", *wrap("Note: " + w)]
    runs = len(d["experiments"])
    lines += ["", "  " + paint("dim", f"{runs} run{'s' if runs != 1 else ''}, {d['duration']:.0f} s."
                                      + (" Made in temporary clones, not in your folder." if untouched else ""))]
    return "\n".join(lines)
