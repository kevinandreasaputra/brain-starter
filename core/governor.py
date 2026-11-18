"""Hardware resource governor (Linux-first, multiplatform fallback).

Reads real numbers without psutil:
  Linux   -> /proc/meminfo, /proc/loadavg
  macOS   -> sysctl hw.memsize / hw.pagesize + `vm_stat`
  Windows -> ctypes GlobalMemoryStatusEx (load average unavailable)

SIGSTOP/SIGCONT preemption is POSIX-only; on Windows the helpers report
`supported=False` instead of raising, so the rest of the system keeps working.
"""

from __future__ import annotations

import os
import signal
import sys
import time
from pathlib import Path

from . import config

_IS_WIN = sys.platform.startswith("win")
_CACHE: dict = {"ts": 0.0, "value": None}


# ------------------------------------------------------------------ memory probes

def _linux_mem() -> dict | None:
    try:
        info = {}
        with open("/proc/meminfo", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                key, _, rest = line.partition(":")
                value = rest.strip().split(" ")[0]
                if value.isdigit():
                    info[key] = int(value) * 1024
        total = info.get("MemTotal")
        if not total:
            return None
        available = info.get("MemAvailable")
        if available is None:
            available = (info.get("MemFree", 0) + info.get("Buffers", 0)
                         + info.get("Cached", 0) + info.get("SReclaimable", 0))
        return {"total": total, "available": available, "source": "linux/proc"}
    except OSError:
        return None


def _mac_mem() -> dict | None:
    try:
        import subprocess

        total = int(subprocess.check_output(
            ["sysctl", "-n", "hw.memsize"], text=True, timeout=2).strip())
        vm = subprocess.check_output(["vm_stat"], text=True, timeout=2)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    pages = {}
    page_size = 4096
    for line in vm.splitlines():
        if "page size of" in line:
            digits = "".join(ch for ch in line if ch.isdigit())
            if digits:
                page_size = int(digits)
        elif ":" in line:
            key, _, rest = line.partition(":")
            value = rest.strip().rstrip(".").replace(".", "").strip()
            if value.isdigit():
                pages[key.strip()] = int(value)
    if not pages:
        return None
    free = (pages.get("Pages free", 0) + pages.get("Pages inactive", 0)
            + pages.get("Pages speculative", 0) + pages.get("Pages purgeable", 0))
    return {"total": total, "available": free * page_size, "source": "darwin/vm_stat"}


def _win_mem() -> dict | None:
    try:
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return None
        return {"total": int(stat.ullTotalPhys), "available": int(stat.ullAvailPhys),
                "source": "windows/GlobalMemoryStatusEx"}
    except Exception:
        return None


def memory(max_age_ms: int | None = None) -> dict | None:
    """Cached physical memory sample in bytes."""
    max_age = (max_age_ms if max_age_ms is not None
               else int(config.get("governor.sample_cache_ms", 1500))) / 1000.0
    now = time.monotonic()
    if _CACHE["value"] is not None and (now - _CACHE["ts"]) < max_age:
        return _CACHE["value"]

    sample = None
    if sys.platform.startswith("linux") or sys.platform == "android":
        sample = _linux_mem()
    elif sys.platform == "darwin":
        sample = _mac_mem()
    elif _IS_WIN:
        sample = _win_mem()
    if sample is None:  # last resort
        sample = _mac_mem() if sys.platform == "darwin" else None

    if sample:
        total = sample["total"]
        available = min(sample["available"], total)
        sample["used"] = max(0, total - available)
        sample["used_pct"] = round(100.0 * sample["used"] / total, 1) if total else 0.0
        sample["total_gb"] = round(total / (1024 ** 3), 2)
        sample["used_gb"] = round(sample["used"] / (1024 ** 3), 2)
        sample["ts"] = time.time()
        _CACHE.update(ts=now, value=sample)
    return sample


# ------------------------------------------------------------------ load average

def load() -> dict:
    cores = os.cpu_count() or 1
    values = None
    getter = getattr(os, "getloadavg", None)
    if getter is not None:
        try:
            values = getter()
        except (OSError, ValueError):
            values = None
    if not values:
        return {"load1": 0.0, "load5": 0.0, "load15": 0.0, "cores": cores,
                "source": "unavailable"}
    return {"load1": round(values[0], 2), "load5": round(values[1], 2),
            "load15": round(values[2], 2), "cores": cores, "source": "os.getloadavg"}


# ---------------------------------------------------------------------- verdict

def snapshot(max_age_ms: int | None = None) -> dict:
    mem = memory(max_age_ms)
    loadinfo = load()
    warn = float(config.get("governor.ram_warn_pct", 70))
    critical = float(config.get("governor.ram_critical_pct", 82))
    pct = mem["used_pct"] if mem else 0.0
    level = "critical" if pct >= critical else ("warn" if pct >= warn else "ok")
    return {
        "ram_pct": pct,
        "ram_used_gb": mem["used_gb"] if mem else None,
        "ram_total_gb": mem["total_gb"] if mem else None,
        "ram_source": mem["source"] if mem else "unavailable",
        "load1": loadinfo["load1"],
        "cores": loadinfo["cores"],
        "level": level,
        "thresholds": {"warn": warn, "critical": critical},
    }


def can_spawn_worker(weight: str = "light", max_age_ms: int | None = None) -> dict:
    """Gate for starting a harness process (Celeron N4020 protection)."""
    snap = snapshot(max_age_ms)
    weight = weight if weight in ("light", "heavy") else "light"
    warn = snap["thresholds"]["warn"]
    critical = snap["thresholds"]["critical"]
    per_core = float(config.get("governor.load_per_core_warn", 1.5))
    reasons = []

    if snap["ram_pct"] >= critical:
        reasons.append(f"RAM {snap['ram_pct']}% >= critical {critical}%")
    if weight == "heavy":
        if snap["ram_pct"] >= warn:
            reasons.append(f"RAM {snap['ram_pct']}% >= heavy ceiling {warn}%")
        if snap["load1"] >= snap["cores"] * per_core:
            reasons.append(f"load {snap['load1']} >= {snap['cores']}x{per_core}")

    return {"allowed": not reasons, "weight": weight, "reason": "; ".join(reasons),
            "snapshot": snap}


def format_line(snap: dict | None = None) -> str:
    snap = snap or snapshot()
    if snap["ram_pct"] is None:
        return "RAM n/a"
    return (f"RAM {snap['ram_pct']:.0f}% "
            f"{snap['ram_used_gb']:.1f}/{snap['ram_total_gb']:.1f}GB "
            f"({snap['ram_source']}) "
            f"load {snap['load1']:.2f}/{snap['cores']}c \u00b7 {snap['level']}")


# ------------------------------------------------------------ process controller

def proc_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if _IS_WIN:
        try:
            import ctypes
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
                return True
            return False
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _send(pid: int, sig: int):
    if _IS_WIN:
        return False, "POSIX signals are not available on Windows"
    if not proc_alive(pid):
        return False, f"pid {pid} not running"
    try:
        os.kill(pid, sig)
        return True, f"signal {sig} -> pid {pid}"
    except (OSError, ValueError) as exc:
        return False, str(exc)


def pause_employee(pid: int):
    """SIGSTOP: freeze a low-priority worker while RAM is tight."""
    return _send(pid, getattr(signal, "SIGSTOP", signal.SIGTERM))


def resume_employee(pid: int):
    """SIGCONT: thaw a paused worker."""
    return _send(pid, getattr(signal, "SIGCONT", 0))


def terminate_employee(pid: int):
    """SIGTERM: graceful stop."""
    return _send(pid, signal.SIGTERM)


def signals_supported() -> bool:
    return not _IS_WIN and hasattr(signal, "SIGSTOP") and hasattr(signal, "SIGCONT")
