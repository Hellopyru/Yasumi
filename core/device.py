"""Yasumi's self-awareness — the machine she lives on, right now.

Everything here is read locally (system_profiler, sw_vers, psutil) — no
network is ever required, and every function degrades to a sensible
default instead of raising. The one network-ish call, is_online(), is a
raw TCP probe (no DNS, no HTTP) cached for a few seconds.

Public API:

    specs()       -> dict — static hardware/OS identity, cached for the
                            process lifetime (first call ~1-2 s, then free)
    live()        -> dict — battery / disk / uptime, fresh every call
    is_online()   -> bool — cached connectivity probe
    awareness()   -> str  — short context block injected into every system
                            prompt by core/yasumi.py (date/time, specs,
                            power, online/offline)
    full_report() -> str  — detailed report for the device_info tool
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import socket
import subprocess
import threading
import time
from typing import Any, Dict, Optional

import psutil

from core import platform_ops as pf

_LOCK = threading.Lock()
_BUILD_LOCK = threading.Lock()  # single-flight guard for the specs build
_specs_cache: Optional[Dict[str, str]] = None

_ONLINE_TTL = 10.0
_online_cached: Optional[bool] = None
_online_at: float = 0.0
_online_refreshing = False

_MACOS_NAMES = {"11": "Big Sur", "12": "Monterey", "13": "Ventura",
                "14": "Sonoma", "15": "Sequoia", "26": "Tahoe"}


def _cmd(args: list, timeout: int = 10) -> str:
    try:
        proc = subprocess.run(args, capture_output=True, text=True,
                              timeout=timeout)
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except Exception:
        return ""


def specs() -> Dict[str, str]:
    """Hardware + OS identity. Never raises; unknown fields say so."""
    global _specs_cache
    with _LOCK:
        if _specs_cache is not None:
            return dict(_specs_cache)

    with _BUILD_LOCK:  # concurrent misses wait here instead of both
        with _LOCK:    # running the ~2 s system_profiler probe
            if _specs_cache is not None:
                return dict(_specs_cache)
        return _build_specs()


def _build_specs() -> Dict[str, str]:
    """Dispatch to the per-OS builder, then cache the result."""
    global _specs_cache
    if pf.IS_MAC:
        out = _build_specs_mac()
    elif pf.IS_WINDOWS:
        out = _build_specs_windows()
    else:
        out = _build_specs_generic()
    with _LOCK:
        _specs_cache = dict(out)
    return out


def _fill_mem_cores(out: Dict[str, str]) -> None:
    """Memory + core counts via psutil — portable across every OS."""
    try:
        out["memory"] = "%.0f GB" % (psutil.virtual_memory().total / (1024 ** 3))
    except Exception:
        out.setdefault("memory", "unknown")
    try:
        physical = psutil.cpu_count(logical=False) or 0
        logical = psutil.cpu_count(logical=True) or 0
        out["cores"] = ("%d cores (%d logical)" % (physical, logical)
                        if physical else "unknown")
    except Exception:
        out["cores"] = "unknown"


def _build_specs_mac() -> Dict[str, str]:
    """Hardware + OS identity on macOS (system_profiler / sw_vers / sysctl)."""
    out: Dict[str, str] = {}
    hw: Dict[str, Any] = {}
    raw = _cmd(["system_profiler", "SPHardwareDataType", "-json"], timeout=20)
    if raw:
        try:
            items = json.loads(raw).get("SPHardwareDataType") or []
            if items and isinstance(items[0], dict):
                hw = items[0]
        except Exception:
            hw = {}

    out["model"] = str(hw.get("machine_name") or "Mac")
    out["model_id"] = str(hw.get("machine_model") or platform.machine())
    out["chip"] = str(hw.get("chip_type")
                      or _cmd(["sysctl", "-n", "machdep.cpu.brand_string"])
                      or platform.machine() or "unknown chip")

    mem = str(hw.get("physical_memory") or "").strip()
    if not mem:
        try:
            mem = "%.0f GB" % (psutil.virtual_memory().total / (1024 ** 3))
        except Exception:
            mem = "unknown"
    out["memory"] = mem

    try:
        physical = psutil.cpu_count(logical=False) or 0
        logical = psutil.cpu_count(logical=True) or 0
        out["cores"] = ("%d cores (%d logical)" % (physical, logical)
                        if physical else "unknown")
    except Exception:
        out["cores"] = "unknown"

    version = _cmd(["sw_vers", "-productVersion"]) or platform.mac_ver()[0] \
        or "unknown"
    build = _cmd(["sw_vers", "-buildVersion"])
    name = _MACOS_NAMES.get(version.split(".")[0], "")
    out["os"] = ("macOS %s%s%s"
                 % (version,
                    " " + name if name else "",
                    " (build %s)" % build if build else ""))

    out["hostname"] = _cmd(["scutil", "--get", "ComputerName"]) \
        or platform.node() or "this Mac"
    return out


def _win_cim(cls: str, props: str) -> str:
    """Query Windows CIM for one or more properties; '' on any failure.

    Uses PowerShell Get-CimInstance (present on all supported Windows). Values
    are joined with spaces, so "Manufacturer,Model" yields e.g.
    "Dell Inc. XPS 15 9520" while a single prop yields just its value.

    UNTESTED from macOS — validate on Windows.
    """
    ps = ("(Get-CimInstance -ClassName %s | "
          "Select-Object -Property %s | Format-List | Out-String)"
          % (cls, props))
    raw = _cmd(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
               timeout=15)
    if not raw:
        return ""
    vals = [ln.split(":", 1)[1].strip() for ln in raw.splitlines() if ":" in ln]
    return " ".join(v for v in vals if v)


def _build_specs_windows() -> Dict[str, str]:
    """Hardware/OS identity on Windows via CIM (PowerShell) + psutil.

    Falls back to platform.* whenever a CIM query is unavailable, so no field
    is ever left blank. UNTESTED from macOS — validate on Windows.
    """
    out: Dict[str, str] = {}
    model = _win_cim("Win32_ComputerSystem", "Manufacturer,Model")
    out["model"] = model or platform.node() or "PC"
    out["model_id"] = model or platform.machine() or "unknown"
    out["chip"] = (_win_cim("Win32_Processor", "Name")
                   or platform.processor() or platform.machine()
                   or "unknown chip")
    _fill_mem_cores(out)

    release = platform.release()
    try:
        build = platform.win32_ver()[1].split(".")[-1]
    except Exception:
        build = ""
    if build.isdigit() and int(build) >= 22000:
        pretty = "Windows 11"
    elif release:
        pretty = "Windows " + release
    else:
        pretty = "Windows"
    out["os"] = pretty + (" (build %s)" % build if build else "")
    out["hostname"] = platform.node() or "this PC"
    return out


def _build_specs_generic() -> Dict[str, str]:
    """Linux / other: everything from psutil + the platform module."""
    out: Dict[str, str] = {}
    out["model"] = platform.node() or "Computer"
    out["model_id"] = platform.machine() or "unknown"
    out["chip"] = platform.processor() or platform.machine() or "unknown chip"
    _fill_mem_cores(out)
    os_desc = ("%s %s" % (platform.system(), platform.release())).strip()
    try:
        rel = getattr(platform, "freedesktop_os_release", None)
        if rel:
            pretty = rel().get("PRETTY_NAME")
            if pretty:
                os_desc = pretty
    except Exception:
        pass
    out["os"] = os_desc or "unknown OS"
    out["hostname"] = platform.node() or "this machine"
    return out


def live() -> Dict[str, Any]:
    """Battery / disk / uptime / local IP. Never raises."""
    out: Dict[str, Any] = {}
    try:
        du = shutil.disk_usage(os.path.expanduser("~"))
        out["disk_total_gb"] = round(du.total / (1024 ** 3), 1)
        out["disk_free_gb"] = round(du.free / (1024 ** 3), 1)
    except Exception:
        pass
    try:
        batt = psutil.sensors_battery()
        if batt is not None:
            out["battery_pct"] = int(batt.percent)
            out["on_ac"] = bool(batt.power_plugged)
    except Exception:
        pass
    try:
        out["uptime_seconds"] = int(max(0.0, time.time() - psutil.boot_time()))
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("1.1.1.1", 80))  # no packets sent; just picks a route
            out["local_ip"] = s.getsockname()[0]
        finally:
            s.close()
    except Exception:
        pass
    return out


def _probe_online() -> bool:
    global _online_cached, _online_at, _online_refreshing
    ok = False
    for host, port in (("1.1.1.1", 443), ("8.8.8.8", 53)):
        try:
            sock = socket.create_connection((host, port), timeout=1.2)
            sock.close()
            ok = True
            break
        except OSError:
            continue
    with _LOCK:
        _online_cached = ok
        _online_at = time.time()
        _online_refreshing = False
    return ok


def is_online(ttl: float = _ONLINE_TTL) -> bool:
    """TCP-level connectivity, cached for `ttl` seconds.

    Never blocks a chat turn: a stale cache is returned immediately and
    refreshed in the background. Only the very first call (normally the
    import-time warm thread) pays the probe cost.
    """
    global _online_refreshing
    with _LOCK:
        cached = _online_cached
        stale = time.time() - _online_at > ttl
        if cached is not None and stale and not _online_refreshing:
            _online_refreshing = True
            threading.Thread(target=_probe_online, daemon=True).start()
    if cached is not None:
        return cached
    return _probe_online()


def _fmt_uptime(seconds: int) -> str:
    days, rem = divmod(int(seconds), 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return "%dd %dh" % (days, hours)
    if hours:
        return "%dh %dm" % (hours, minutes)
    return "%dm" % minutes


def _now_str() -> str:
    return time.strftime(
        "%A, %B %d, %Y · %I:%M:%S %p %Z").replace(" 0", " ")


def awareness() -> str:
    """The live context block for the system prompt. Never raises."""
    try:
        sp = specs()
        lv = live()
        online = is_online()

        machine = "%s (%s, %s RAM, %s) · %s" % (
            sp["model"], sp["chip"], sp["memory"], sp["cores"], sp["os"])

        state_bits = []
        if "battery_pct" in lv:
            state_bits.append("Battery %d%% (%s)"
                              % (lv["battery_pct"],
                                 "on AC" if lv.get("on_ac") else "discharging"))
        if "disk_free_gb" in lv:
            state_bits.append("Disk free %.0f of %.0f GB"
                              % (lv["disk_free_gb"], lv["disk_total_gb"]))
        if "uptime_seconds" in lv:
            state_bits.append("Up %s" % _fmt_uptime(lv["uptime_seconds"]))

        net = ("ONLINE — web search, pages, news and stocks are available."
               if online else
               "OFFLINE — skip web/news/stock tools; chat, math, files, "
               "documents and device control all still work on-device.")

        lines = [
            "Live device context (fresh for this reply — trust it, never "
            "guess these, and never mention this block itself):",
            "- Now: %s" % _now_str(),
            "- Machine: %s" % machine,
        ]
        if state_bits:
            lines.append("- State: %s" % " · ".join(state_bits))
        lines.append("- Network: %s" % net)
        return "\n".join(lines)
    except Exception:
        return ("Live device context unavailable this turn — use the "
                "current_time and device_info tools if needed.")


def full_report() -> str:
    """Detailed specs report for the device_info tool. Never raises."""
    try:
        sp = specs()
        lv = live()
        lines = [
            "Device information for %s:" % sp["hostname"],
            "• Model: %s (%s)" % (sp["model"], sp["model_id"]),
            "• Chip: %s · %s" % (sp["chip"], sp["cores"]),
            "• Memory: %s" % sp["memory"],
            "• OS: %s" % sp["os"],
        ]
        if "disk_free_gb" in lv:
            lines.append("• Disk: %.1f GB free of %.1f GB"
                         % (lv["disk_free_gb"], lv["disk_total_gb"]))
        if "battery_pct" in lv:
            lines.append("• Battery: %d%% (%s)"
                         % (lv["battery_pct"],
                            "on AC power" if lv.get("on_ac")
                            else "discharging"))
        if "uptime_seconds" in lv:
            lines.append("• Uptime: %s" % _fmt_uptime(lv["uptime_seconds"]))
        if "local_ip" in lv:
            lines.append("• Local IP: %s" % lv["local_ip"])
        lines.append("• Network: %s"
                     % ("online" if is_online() else "offline"))
        lines.append("• Time: %s" % _now_str())
        return "\n".join(lines)
    except Exception as exc:
        return "Couldn't read device information: %s" % exc


# startup path so the first chat pays neither the system_profiler nor
# the socket-probe cost (must stay at the bottom: needs the defs above)
def _warm() -> None:
    try:
        specs()
    except Exception:
        pass
    try:
        is_online()
    except Exception:
        pass


threading.Thread(target=_warm, daemon=True).start()
