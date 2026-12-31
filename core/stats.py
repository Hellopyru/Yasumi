"""Live system readouts for the HUD — CPU / GPU / NET / MEM.

Public API (called by server/app.py at /api/stats):

    snapshot() -> dict   — never raises, JSON-serializable, sub-second.

GPU utilization comes from `ioreg` (IOAccelerator "Device Utilization %"),
cached for a couple of seconds so rapid HUD polling doesn't spawn processes.
NET rates are deltas of psutil.net_io_counters() between calls; "pct" is
self-calibrating against the max total rate observed this session.
"""

from __future__ import annotations

import math
import re
import subprocess
import threading
import time
from typing import Any, Dict, Optional, Tuple

import psutil

_LOCK = threading.Lock()

# GPU cache: (value 0-100 or None if unavailable, timestamp)
_GPU_CACHE_TTL = 2.0
_gpu_cached: Optional[float] = None
_gpu_cached_at: float = 0.0

# NET state: previous counters + timestamp, and session max total rate
_NET_RATE_FLOOR_KBPS = 500.0
_net_prev: Optional[Tuple[float, float]] = None  # (bytes_sent, bytes_recv)
_net_prev_ts: float = 0.0
_net_max_rate_kbps: float = _NET_RATE_FLOOR_KBPS

# Prime cpu_percent so the first snapshot() returns a real (non-0.0-forever)
# reading instead of the meaningless first sample.
try:
    psutil.cpu_percent(interval=None)
except Exception:
    pass

_GPU_UTIL_RE = re.compile(r'"Device Utilization %"\s*=\s*(\d+)')


def _clean(value: Any, lo: float = 0.0, hi: float = 100.0) -> float:
    """Cast to a finite, clamped, 1-decimal float. NaN/inf -> 0.0."""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(f) or math.isinf(f):
        return 0.0
    return round(min(hi, max(lo, f)), 1)


def _read_gpu_raw() -> Optional[float]:
    """Query ioreg for GPU utilization. None if unavailable/unparseable."""
    try:
        proc = subprocess.run(
            ["ioreg", "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator"],
            capture_output=True, text=True, timeout=3,
        )
        if proc.returncode != 0 or not proc.stdout:
            return None
        m = _GPU_UTIL_RE.search(proc.stdout)
        if not m:
            return None
        return min(100.0, max(0.0, float(m.group(1))))
    except Exception:
        return None


def _gpu() -> Tuple[float, bool]:
    """(gpu 0-100, available) — cached for _GPU_CACHE_TTL seconds."""
    global _gpu_cached, _gpu_cached_at
    now = time.time()
    if now - _gpu_cached_at <= _GPU_CACHE_TTL and _gpu_cached_at > 0.0:
        cached = _gpu_cached
        return (0.0, False) if cached is None else (cached, True)
    raw = _read_gpu_raw()
    _gpu_cached = raw
    _gpu_cached_at = now
    return (0.0, False) if raw is None else (raw, True)


def _net() -> Dict[str, float]:
    """Up/down KB/s since the previous call + self-calibrating pct."""
    global _net_prev, _net_prev_ts, _net_max_rate_kbps
    up_kbps = 0.0
    down_kbps = 0.0
    now = time.time()
    try:
        counters = psutil.net_io_counters()
        cur = (float(counters.bytes_sent), float(counters.bytes_recv))
    except Exception:
        cur = None

    if cur is not None and _net_prev is not None:
        dt = now - _net_prev_ts
        if dt > 0:
            up_kbps = max(0.0, (cur[0] - _net_prev[0]) / dt / 1024.0)
            down_kbps = max(0.0, (cur[1] - _net_prev[1]) / dt / 1024.0)
    if cur is not None:
        _net_prev = cur
        _net_prev_ts = now

    total = up_kbps + down_kbps
    _net_max_rate_kbps = max(_net_max_rate_kbps, total, _NET_RATE_FLOOR_KBPS)
    pct = min(100.0, total / _net_max_rate_kbps * 100.0)
    return {
        "up_kbps": _clean(up_kbps, hi=float("1e12")),
        "down_kbps": _clean(down_kbps, hi=float("1e12")),
        "pct": _clean(pct),
    }


def snapshot() -> Dict[str, Any]:
    """One HUD frame of system stats. Never raises; always JSON-safe."""
    try:
        with _LOCK:
            try:
                cpu = psutil.cpu_percent(interval=None)
            except Exception:
                cpu = 0.0
            try:
                mem = psutil.virtual_memory().percent
            except Exception:
                mem = 0.0
            gpu, gpu_available = _gpu()
            net = _net()
            try:
                uptime = int(max(0.0, time.time() - psutil.boot_time()))
            except Exception:
                uptime = 0
            try:
                processes = len(psutil.pids())
            except Exception:
                processes = 0
            return {
                "cpu": _clean(cpu),
                "gpu": _clean(gpu),
                "gpu_available": bool(gpu_available),
                "mem": _clean(mem),
                "net": net,
                "uptime_seconds": int(uptime),
                "processes": int(processes),
            }
    except Exception:
        return {
            "cpu": 0.0,
            "gpu": 0.0,
            "gpu_available": False,
            "mem": 0.0,
            "net": {"up_kbps": 0.0, "down_kbps": 0.0, "pct": 0.0},
            "uptime_seconds": 0,
            "processes": 0,
        }
