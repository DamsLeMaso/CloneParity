"""Run a command with a timeout and kill its whole process tree."""

from __future__ import annotations

import os
import re
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence, Union

Command = Union[str, Sequence[str]]
NOT_STARTED = "could not start command"


@dataclass
class RunOutcome:
    returncode: int | None
    timed_out: bool
    duration: float
    output_tail: str
    error: str = ""
    resources: dict | None = None

    @property
    def passed(self) -> bool:
        return self.returncode == 0 and not self.timed_out and not self.error


class _WindowsJob:
    """A job object that holds the command and every process it starts.

    The command is created suspended, put in the job, then resumed, so even
    its first child cannot escape. Closing or terminating the job kills all
    of them (JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE). Any failure leaves
    ``self.handle`` empty and the caller falls back to taskkill /T.
    """

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self.handle = None
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
        k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
        k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        k32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        self._k32 = k32

        class _Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class _Extended(ctypes.Structure):
            _fields_ = [("Basic", _Basic), ("Io", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        self._extended_type = _Extended
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return
        info = _Extended()
        info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            k32.CloseHandle(job)
            return
        self.handle = job

    def adopt(self, proc: subprocess.Popen) -> bool:
        """Put the suspended ``proc`` in the job, then resume it."""
        import ctypes

        handle = int(proc._handle)  # type: ignore[attr-defined]
        ok = bool(self._k32.AssignProcessToJobObject(self.handle, handle))
        ntdll = ctypes.WinDLL("ntdll")
        ntdll.NtResumeProcess.argtypes = (ctypes.c_void_p,)
        ntdll.NtResumeProcess(handle)
        return ok

    def resources(self):
        """Job CPU and peak committed memory at command exit, before cleanup."""
        import ctypes
        from ctypes import wintypes

        class Accounting(ctypes.Structure):
            _fields_ = [("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64),
                        ("ThisPeriodTotalUserTime", ctypes.c_int64), ("ThisPeriodTotalKernelTime", ctypes.c_int64),
                        ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                        ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD)]

        query = self._k32.QueryInformationJobObject
        query.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID)
        query.restype = wintypes.BOOL
        cpu = Accounting()
        mem = self._extended_type()
        if not query(self.handle, 1, ctypes.byref(cpu), ctypes.sizeof(cpu), None):
            return {}
        if not query(self.handle, 9, ctypes.byref(mem), ctypes.sizeof(mem), None):
            return {}
        return {"cpu_seconds": (cpu.TotalUserTime + cpu.TotalKernelTime) / 10000000,
                "peak_memory_bytes": int(mem.PeakJobMemoryUsed),
                "memory_kind": "peak_job_committed_memory",
                "scope": "windows_job_at_root_exit"}

    def close(self, kill: bool = True) -> None:
        if self.handle:
            if kill:
                self._k32.TerminateJobObject(self.handle, 1)
            self._k32.CloseHandle(self.handle)
            self.handle = None


def _new_job() -> "_WindowsJob | None":
    try:
        job = _WindowsJob()
    except (OSError, AttributeError, ImportError):
        return None
    return job if job.handle else None


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        taskkill = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
        subprocess.run([taskkill, "/F", "/T", "/PID", str(proc.pid)],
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


def _decode(data: bytes, ansi: str = "mbcs", oem: str = "oem") -> str:
    """Text of a command's output. On Windows, cmd.exe writes in the console
    (OEM) code page and many programs in the system (ANSI) one: a line that is
    not UTF-8 is read with the one its accented letters belong to."""
    if os.name != "nt" and ansi == "mbcs":
        return data.decode("utf-8", "replace")

    def line_text(line: bytes) -> str:
        try:
            return line.decode("utf-8")
        except UnicodeDecodeError:
            low = sum(0x80 <= byte < 0xB0 for byte in line)
            return line.decode(oem if low >= sum(byte >= 0xC0 for byte in line) else ansi, "replace")
    return "\n".join(map(line_text, data.split(b"\n")))


def _tail(path: Path, lines: int) -> str:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 65536))
            data = fh.read()
    except OSError:
        return ""
    if size > 65536:  # it may start in the middle of a character
        data = data.lstrip(bytes(range(0x80, 0xC0)))
    text = _decode(data).rstrip()
    return "\n".join(text.splitlines()[-lines:]) if lines > 0 else ""


def _wait(proc: subprocess.Popen, timeout: float | None, cancel, counters=None) -> int:
    """proc.wait(timeout), raising KeyboardInterrupt when ``cancel`` (an
    object with is_set(), e.g. threading.Event) becomes set.

    Polls rather than calling proc.wait() in short steps. On Windows a long
    wait is not interrupted by Ctrl+C, and the command, in its own process
    group, does not get it. Python 3.10's Popen.wait(timeout) has its own
    problem: an interruption handled as a step ends waits again for the child
    with the time left, which is negative by then, and Windows reads that as
    a wait of about 49 days, so Ctrl+C took effect only when the command ended."""
    deadline = None if timeout is None else time.monotonic() + timeout
    delay = 0.0005
    if counters is not None:
        from .resources import poll_with_rusage
    while True:
        code = poll_with_rusage(proc, counters) if counters is not None else proc.poll()
        if code is not None:
            return code
        if cancel is not None and cancel.is_set():
            raise KeyboardInterrupt
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise subprocess.TimeoutExpired(proc.args, timeout)
            delay = min(delay, left)
        time.sleep(delay)
        delay = min(delay * 2, 0.05)


def _windows_find(name: str, cwd: str, env: dict) -> str | None:
    """Find a program as a Windows shell does: with the PATHEXT extensions
    (`npm` is `npm.cmd`), and relative to ``cwd``, the checkout."""
    values = {k.upper(): v for k, v in env.items()}
    exts = [e for e in (values.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";") if e]
    known = os.path.splitext(name)[1].lower() in [e.lower() for e in exts]
    exts = [""] if known else [*exts, ""]
    folders = [cwd]
    if not os.path.dirname(name):
        folders = [os.path.join(cwd, p.strip('"')) for p in values.get("PATH", "").split(os.pathsep) if p] + folders
    for folder in folders:
        for ext in exts:
            path = os.path.normpath(os.path.join(folder, name + ext))
            if os.path.isfile(path):
                return path
    return None


def _batch_line(parts: list[str]) -> str:
    """Command line that has cmd.exe pass each part unchanged to a batch file."""
    if any(ch in part for part in parts for ch in '"\r\n') or sum(part.count("%") for part in parts) > 1:
        raise OSError(f"`{parts[0]}` is a batch file and an argument contains a quote, a line break or `%...%`: "
                      "give the whole command as one quoted string instead")
    quoted = []
    for part in parts:
        if not re.fullmatch(r"[\w\-./\\:@+~$#*?\[\]{}]+", part):  # others keep `if "%1"=="test"` working
            slashes = len(part) - len(part.rstrip("\\"))
            part = f'"{part}{chr(92) * slashes}"'
        quoted.append(part)
    return f'"{os.environ.get("COMSPEC") or "cmd.exe"}" /d /s /v:off /c "{" ".join(quoted)}"'


def _windows_start(command: list[str], kwargs: dict) -> subprocess.Popen:
    """Popen after finding the program ourselves. CreateProcess only completes
    `.exe`, and first looks next to this Python and in the current directory
    of this process, usually the user's repository, where it would find a
    file that the checkout lacks."""
    found = _windows_find(command[0], kwargs["cwd"], kwargs["env"])
    if found is None:
        raise FileNotFoundError(f"`{command[0]}` was not found")
    if found.lower().endswith((".bat", ".cmd")):
        return subprocess.Popen(_batch_line([found, *command[1:]]), **kwargs)
    return subprocess.Popen([found, *command[1:]], **kwargs)


def run_command(command: Command, cwd: Path, env: dict, timeout: float | None,
                log_path: Path, tail_lines: int = 40, cancel=None, collect_resources=False) -> RunOutcome:
    """Run ``command`` (a string goes through the shell) in ``cwd``.

    stdout and stderr go to ``log_path``. On timeout or interruption, the
    whole process tree is killed. Processes left behind when the command
    exits are killed too: on POSIX those still in its session, on Windows
    those in its job object. A process that leaves the session (setsid,
    double fork into a new session) or the job is not tracked.
    """
    shell = isinstance(command, str)
    kwargs: dict = {}
    job = _new_job() if os.name == "nt" else None
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | (0x4 if job else 0)  # CREATE_SUSPENDED
    else:
        kwargs["start_new_session"] = True
    start = time.monotonic()
    with open(log_path, "wb") as out:
        try:
            kwargs.update(cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
            if os.name == "nt" and not shell:
                proc = _windows_start([str(part) for part in command], kwargs)
            else:
                proc = subprocess.Popen(command if shell else list(command), shell=shell, **kwargs)
        except OSError as exc:
            if job:
                job.close()
            return RunOutcome(None, False, time.monotonic() - start, "",
                              f"{NOT_STARTED}: {exc}")
        if job and not job.adopt(proc):
            job.close(kill=False)
            job = None
        timed_out = False
        counters = {} if collect_resources else None
        try:
            code: int | None = _wait(proc, timeout, cancel, counters if os.name != "nt" else None)
            if collect_resources and job:
                try:
                    counters = job.resources()
                except (OSError, AttributeError, ValueError):
                    counters = {}
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            code, timed_out = None, True
        except BaseException:  # KeyboardInterrupt and friends
            _kill_tree(proc)
            raise
        finally:
            if job:
                job.close()  # leftovers on Windows
        if os.name != "nt" and not timed_out:
            try:
                os.killpg(proc.pid, signal.SIGKILL)  # leftovers in the session
            except (ProcessLookupError, PermissionError):
                pass
    return RunOutcome(code, timed_out, time.monotonic() - start, _tail(log_path, tail_lines),
                      resources=counters or None)
