"""Run a command with a timeout and kill its whole process tree."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence, Union

Command = Union[str, Sequence[str]]


@dataclass
class RunOutcome:
    returncode: int | None
    timed_out: bool
    duration: float
    output_tail: str
    error: str = ""

    @property
    def passed(self) -> bool:
        return self.returncode == 0 and not self.timed_out and not self.error


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def _tail(path: Path, lines: int) -> str:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 65536))
            data = fh.read()
    except OSError:
        return ""
    text = data.decode("utf-8", "replace").rstrip()
    return "\n".join(text.splitlines()[-lines:]) if lines > 0 else ""


def run_command(command: Command, cwd: Path, env: dict, timeout: float | None,
                log_path: Path, tail_lines: int = 20) -> RunOutcome:
    """Run ``command`` (a string goes through the shell) in ``cwd``.

    stdout and stderr go to ``log_path``. On timeout or interruption, the
    whole process tree is killed. On POSIX, processes left behind in the
    command's session are also killed when it exits.
    """
    shell = isinstance(command, str)
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    start = time.monotonic()
    with open(log_path, "wb") as out:
        try:
            proc = subprocess.Popen(
                command if shell else list(command), shell=shell, cwd=str(cwd), env=env,
                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, **kwargs,
            )
        except OSError as exc:
            return RunOutcome(None, False, time.monotonic() - start, "",
                              f"could not start command: {exc}")
        timed_out = False
        try:
            code: int | None = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            code, timed_out = None, True
        except BaseException:  # KeyboardInterrupt and friends
            _kill_tree(proc)
            raise
        if os.name != "nt" and not timed_out:
            try:
                os.killpg(proc.pid, signal.SIGKILL)  # leftovers in the session
            except (ProcessLookupError, PermissionError):
                pass
    return RunOutcome(code, timed_out, time.monotonic() - start, _tail(log_path, tail_lines))
