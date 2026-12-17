"""Conservative opt-in worker planning; estimates are not resource enforcement."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

MIB = 1024 * 1024
MAX_MIB = 1024 * 1024


def _cpu_quota(raw):
    quota, period = raw.split()
    period = int(period)
    if period <= 0:
        raise ValueError("invalid CPU period")
    if quota == "max":
        return None
    quota = int(quota)
    if quota <= 0:
        raise ValueError("invalid CPU quota")
    return max(1, quota // period)


def _positive_read(path):
    raw = path.read_text(encoding="ascii").strip()
    if raw == "max":
        return None
    value = int(raw)
    if value < 0:
        raise ValueError("invalid resource counter")
    return value


def _linux_limits(cgroup_file=Path('/proc/self/cgroup'), mount=Path('/sys/fs/cgroup'),
                  meminfo=Path('/proc/meminfo')):
    """Best effort for the conventional cgroup v2 mount and its visible ancestors."""
    cpus, memory, observed = [], [], []
    try:
        for line in meminfo.read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                value, unit = line.split()[1:]
                if unit == "kB" and int(value) >= 0:
                    memory.append(int(value) * 1024)
                    observed.append("linux_mem_available")
                break
    except (OSError, ValueError, UnicodeError):
        pass
    try:
        rows = [line[3:] for line in cgroup_file.read_text(encoding="utf-8").splitlines()
                if line.startswith("0::/")]
        if len(rows) != 1:
            return cpus, memory, observed
        base = mount.resolve(strict=True)
        group = (base / rows[0].lstrip('/')).resolve(strict=True)
        if not group.is_relative_to(base):
            return cpus, memory, observed
    except (OSError, ValueError, UnicodeError):
        return cpus, memory, observed
    while True:
        try:
            quota = _cpu_quota((group / 'cpu.max').read_text(encoding='ascii'))
            if quota is not None:
                cpus.append(quota)
                if 'cgroup_v2_cpu_quota' not in observed:
                    observed.append('cgroup_v2_cpu_quota')
        except (OSError, ValueError, UnicodeError):
            pass
        try:
            limit = _positive_read(group / 'memory.max')
            used = _positive_read(group / 'memory.current')
            if limit is not None and used is not None:
                memory.append(max(0, limit - used))
                if 'cgroup_v2_memory_headroom' not in observed:
                    observed.append('cgroup_v2_memory_headroom')
        except (OSError, ValueError, UnicodeError):
            pass
        if group == base:
            break
        group = group.parent
    return cpus, memory, observed


def host_capacity():
    cpu = []
    observed = []
    for getter in (getattr(os, 'process_cpu_count', None), os.cpu_count):
        if getter is not None:
            value = getter()
            if value is not None and value > 0:
                cpu.append(value)
    if hasattr(os, 'sched_getaffinity'):
        try:
            count = len(os.sched_getaffinity(0))
            if count:
                cpu.append(count)
                observed.append('cpu_affinity')
        except OSError:
            pass
    memory = []
    if sys.platform.startswith('linux'):
        quotas, memory, sources = _linux_limits()
        cpu.extend(quotas)
        observed.extend(sources)
    try:
        disk = shutil.disk_usage(tempfile.gettempdir()).free
        observed.append('temporary_volume_free_space')
    except OSError:
        disk = None
    return {"cpus": min(cpu) if cpu else 1,
            "memory_mib": min(memory) // MIB if memory else None,
            "disk_mib": disk // MIB if disk is not None else None,
            "observed": observed}


def plan_workers(tasks, worker_memory_mib, memory_budget_mib, worker_disk_mib,
                 disk_budget_mib, capacity):
    """All budgets exclude shared seed/controller overhead reserved by the caller."""
    values = (worker_memory_mib, memory_budget_mib, worker_disk_mib, disk_budget_mib)
    if any(type(n) is not int or not 1 <= n <= MAX_MIB for n in values):
        raise ValueError("auto jobs requires four positive MiB estimates/budgets")
    if type(tasks) is not int or not 1 <= tasks <= 384:
        raise ValueError("invalid task count")
    cpu = capacity['cpus']
    memory = capacity['memory_mib']
    disk = capacity['disk_mib']
    if type(cpu) is not int or cpu < 1 or any(n is not None and (type(n) is not int or n < 0)
                                             for n in (memory, disk)):
        raise ValueError("invalid resource capacity")
    usable_memory = min(memory_budget_mib, memory) if memory is not None else memory_budget_mib
    usable_disk = min(disk_budget_mib, disk) if disk is not None else 0
    limits = {"maximum": 4, "tasks": tasks, "cpus": cpu,
              "memory": usable_memory // worker_memory_mib,
              "disk": usable_disk // worker_disk_mib}
    jobs = min(limits.values())
    return {"jobs": jobs, "limits": limits,
            "limiting_factors": sorted(k for k, v in limits.items() if v == jobs),
            "capacity": capacity, "worker_memory_mib": worker_memory_mib,
            "worker_disk_mib": worker_disk_mib, "memory_budget_mib": memory_budget_mib,
            "disk_budget_mib": disk_budget_mib,
            "usable_memory_mib": usable_memory, "usable_disk_mib": usable_disk,
            "enforced_resource_limits": False}
