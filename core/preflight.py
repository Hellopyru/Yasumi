"""Pre-execution diagnostics — can this machine actually run this model?

`doctor.py` answers "is the stack installed?". This answers the harder
question: "will the configured model RUN here, now, without thrashing?"
That gap is not theoretical — a config pointing at a 15 GB model that was
never pulled produced HTTP 400s, and the same model on a 24 GB machine
swaps instead of running.

Design constraints (per the perf brief):
  * Zero cost on the hot path — static facts (RAM, cores) are measured once
    per process; the only per-call work is one cached HTTP GET to Ollama.
  * Never raises. Every probe degrades to "unknown", never to an exception.
  * No dependency beyond psutil/requests, both already required.

Public API:
    check(config, force=False) -> Report   # cached ~30s
    assert_runnable(config)    -> (bool, str)  # one-line gate for callers
"""

from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import requests

try:
    import psutil
except Exception:                                    # pragma: no cover
    psutil = None                                    # type: ignore

_TTL = 30.0
# keyed on the models/url actually being checked — otherwise switching model
# in Settings would serve a stale verdict for up to _TTL seconds
_cache: Dict[str, Any] = {"at": 0.0, "report": None, "key": None}

# A model needs roughly its on-disk weight resident, plus KV-cache/runtime.
# 1.25x is the empirically safe multiplier for llama.cpp-class runtimes.
_RUNTIME_OVERHEAD = 1.25
_MIN_FREE_DISK_GB = 2.0


@dataclass
class Report:
    ok: bool = False
    fatal: List[str] = field(default_factory=list)
    warn: List[str] = field(default_factory=list)
    facts: Dict[str, Any] = field(default_factory=dict)

    def summary(self) -> str:
        if self.fatal:
            return "BLOCKED: " + "; ".join(self.fatal)
        if self.warn:
            return "OK with warnings: " + "; ".join(self.warn)
        return "OK: all preflight checks passed."


def _ram() -> Dict[str, float]:
    """(total_gb, available_gb). Zeros mean 'unknown' — never raises."""
    if psutil is None:
        return {"total_gb": 0.0, "available_gb": 0.0}
    try:
        vm = psutil.virtual_memory()
        return {"total_gb": vm.total / 2**30,
                "available_gb": vm.available / 2**30}
    except Exception:
        return {"total_gb": 0.0, "available_gb": 0.0}


def _free_disk_gb(path: str) -> float:
    try:
        return shutil.disk_usage(path).free / 2**30
    except Exception:
        return 0.0


def _catalog(base_url: str, timeout: float = 2.0) -> Optional[Dict[str, float]]:
    """{model_name: size_gb} from Ollama, or None if the engine is unreachable
    (None and {} mean different things: unreachable vs. reachable-but-empty)."""
    try:
        r = requests.get(base_url.rstrip("/") + "/api/tags", timeout=timeout)
        if not r.ok:
            return None
        out: Dict[str, float] = {}
        for m in (r.json().get("models") or []):
            name = str(m.get("name") or "")
            if name:
                out[name] = float(m.get("size") or 0) / 2**30
        return out
    except Exception:
        return None


def _resolve(name: str, catalog: Dict[str, float]) -> Optional[str]:
    """Ollama treats 'llava' and 'llava:latest' as the same tag."""
    if name in catalog:
        return name
    if ":" not in name and name + ":latest" in catalog:
        return name + ":latest"
    base = name.split(":", 1)[0]
    for k in catalog:
        if k.split(":", 1)[0] == base:
            return k
    return None


def check(config: Dict[str, Any], force: bool = False) -> Report:
    """Full preflight. Cached for ~30s so callers may call it freely."""
    now = time.time()
    try:
        e = (config or {}).get("engine") or {}
        key = "|".join((
            str(e.get("base_url")), str(e.get("model")), str(e.get("embed_model")),
            str(((config or {}).get("fast_engine") or {}).get("model")),
            str(((config or {}).get("vision_engine") or {}).get("model"))))
    except Exception:
        key = "?"
    if (not force and _cache["report"] is not None
            and _cache["key"] == key and now - _cache["at"] < _TTL):
        return _cache["report"]                        # type: ignore[return-value]

    rep = Report()
    try:
        engine = (config or {}).get("engine") or {}
        base_url = str(engine.get("base_url") or "http://127.0.0.1:11434")

        ram = _ram()
        rep.facts.update(ram)
        if psutil is not None:
            try:
                rep.facts["cores"] = psutil.cpu_count(logical=True) or 0
            except Exception:
                rep.facts["cores"] = 0

        disk = _free_disk_gb(os.path.dirname(os.path.abspath(__file__)))
        rep.facts["free_disk_gb"] = disk
        if 0 < disk < _MIN_FREE_DISK_GB:
            rep.warn.append("only %.1f GB disk free" % disk)

        catalog = _catalog(base_url)
        if catalog is None:
            rep.fatal.append("engine unreachable at %s (is Ollama running?)"
                             % base_url)
            _cache.update(at=now, report=rep, key=key)
            return rep

        # every model this config actually depends on
        wanted: Dict[str, str] = {}
        # NB: not `key` — that name holds the cache fingerprint above
        for section, field_name in (("engine", "model"),
                                    ("fast_engine", "model"),
                                    ("vision_engine", "model")):
            val = ((config or {}).get(section) or {}).get(field_name)
            if val:
                wanted[section] = str(val)
        embed = engine.get("embed_model")
        if embed:
            wanted["embed"] = str(embed)

        rep.facts["models"] = {}
        total_gb = ram["total_gb"]
        for section, name in wanted.items():
            resolved = _resolve(name, catalog)
            if resolved is None:
                # the primary engine missing is fatal; helpers only degrade
                msg = ("model '%s' (%s) is not installed — `ollama pull %s`"
                       % (name, section, name))
                (rep.fatal if section == "engine" else rep.warn).append(msg)
                rep.facts["models"][name] = {"installed": False}
                continue
            size = catalog.get(resolved, 0.0)
            need = size * _RUNTIME_OVERHEAD
            entry = {"installed": True, "size_gb": round(size, 2),
                     "needs_gb": round(need, 2)}
            if total_gb and need > total_gb:
                entry["verdict"] = "won't fit"
                (rep.fatal if section == "engine" else rep.warn).append(
                    "%s '%s' needs ~%.1f GB but this machine has %.1f GB RAM"
                    % (section, name, need, total_gb))
            elif total_gb and need > total_gb * 0.7:
                entry["verdict"] = "tight"
                rep.warn.append(
                    "%s '%s' needs ~%.1f GB of %.1f GB RAM — expect swapping "
                    "and slow replies" % (section, name, need, total_gb))
            else:
                entry["verdict"] = "fits"
            rep.facts["models"][name] = entry

        rep.ok = not rep.fatal
    except Exception as exc:
        rep.fatal.append("preflight failed: %s" % exc)
        rep.ok = False

    _cache.update(at=now, report=rep, key=key)
    return rep


def assert_runnable(config: Dict[str, Any]) -> "tuple[bool, str]":
    """One-line gate: (can_run, human_reason). Callers surface `reason`
    verbatim instead of letting the engine fail with an opaque HTTP 400."""
    rep = check(config)
    return rep.ok, rep.summary()
