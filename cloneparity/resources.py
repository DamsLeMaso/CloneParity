"""Per-command resource counters; platform-specific scopes are never mixed."""
from __future__ import annotations

import os
import sys


def poll_with_rusage(proc, counters):
    """Poll/reap our single-owned Popen on POSIX without global child counters."""
    if not hasattr(os, "wait4") or proc.returncode is not None:
        return proc.poll()
    try:
        pid, status, usage = os.wait4(proc.pid, os.WNOHANG)
    except InterruptedError:
        return None
    except ChildProcessError:
        return proc.poll()
    if pid == 0:
        return None
    proc.returncode = os.waitstatus_to_exitcode(status)
    if sys.platform.startswith("linux") or sys.platform == "darwin":
        scale = 1 if sys.platform == "darwin" else 1024
        counters.update(cpu_seconds=usage.ru_utime + usage.ru_stime,
                        peak_memory_bytes=int(usage.ru_maxrss * scale),
                        memory_kind="max_resident_set",
                        scope="wait4_reaped_child_and_accounted_descendants")
    return proc.returncode
