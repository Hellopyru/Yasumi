"""Power modes — the single dial that trades speed/battery for depth/quality.

`neural.power` in config.yaml is one of: low · medium · high · max. Each mode
sets BOTH halves of "how hard the model works":

  • RUNTIME (what Ollama actually loads) — the real power/heat/RAM cost:
      num_ctx     how much context the model holds (4k → 32k)
      num_thread  CPU threads (2 → all cores)
      num_gpu     Metal GPU layers (-1 = all; kept on for speed on Apple GPU)
      num_predict cap on tokens generated per reply (short → unlimited)
      num_batch   prompt-processing batch (small → large)
  • BEHAVIOUR (how hard it thinks):
      max_tool_rounds     how many reason→act cycles a turn may take
      reflection_passes   self-correction retries
      plan_min_complexity when the planner/cognition graph kicks in (lower = more often)
      predict_words       typing-prediction depth
      deep_segment_depth  how finely a prompt is decomposed

So "low" is a fast, cool, battery-sipping assistant that answers shallowly;
"max" holds a huge context, uses every core, never truncates, plans early, and
double-checks itself. The numbers below are the correlation the user asked for.

One dial, read live from config, so switching modes visibly changes both the
machine load and the answer depth.
"""

from __future__ import annotations

import subprocess
import sys
from typing import Any, Dict, Optional

try:
    import psutil
except ImportError:
    psutil = None  # type: ignore

_ORDER = ("low", "medium", "high", "max")

# legacy names (old neural.power / device.profile values) → new scale
_ALIASES = {
    "off": "low", "balanced": "medium", "performance": "high",
    "corsa": "max", "light": "low", "": "high", None: "high",
}


def normalize(mode: Optional[str]) -> str:
    m = str(mode or "").strip().lower()
    if m in _ORDER:
        return m
    return _ALIASES.get(m, "high")


_CORES: Dict[str, int] = {}


def _cores() -> Dict[str, int]:
    if _CORES:
        return _CORES
    physical = 4
    logical = 8
    try:
        if sys.platform == "darwin":
            physical = int(subprocess.check_output(
                ["sysctl", "-n", "hw.perflevel0.physicalcpu"]).decode().strip())
            logical = int(subprocess.check_output(
                ["sysctl", "-n", "hw.logicalcpu"]).decode().strip())
        elif psutil is not None:
            physical = psutil.cpu_count(logical=False) or physical
            logical = psutil.cpu_count(logical=True) or logical
    except Exception:
        pass
    _CORES["physical"] = max(2, physical)
    _CORES["logical"] = max(_CORES["physical"], logical)
    return _CORES


def _threads(mode: str) -> int:
    c = _cores()
    phys, logical = c["physical"], c["logical"]
    if mode == "low":
        return 2
    if mode == "medium":
        return max(3, phys)
    if mode == "high":
        return max(phys + 1, phys + (logical - phys) // 2)
    return logical


# behavioural knobs per mode (runtime is computed so thread count fits the box)
_BEHAVIOUR: Dict[str, Dict[str, Any]] = {
    "low": {
        "num_ctx": 4096, "num_predict": 512, "num_batch": 512,
        "max_tool_rounds": 3, "reflection_passes": 1,
        "plan_min_complexity": 99,
        "predict_words": 1, "deep_segment_depth": 2, "cognition": False,
    },
    "medium": {
        "num_ctx": 8192, "num_predict": 1024, "num_batch": 1024,
        "max_tool_rounds": 6, "reflection_passes": 2,
        "plan_min_complexity": 2,
        "predict_words": 4, "deep_segment_depth": 3, "cognition": True,
    },
    "high": {
        "num_ctx": 16384, "num_predict": 2048, "num_batch": 2048,
        "max_tool_rounds": 10, "reflection_passes": 2,
        "plan_min_complexity": 2,
        "predict_words": 6, "deep_segment_depth": 3, "cognition": True,
    },
    "max": {
        "num_ctx": 32768, "num_predict": -1, "num_batch": 8192,
        "max_tool_rounds": 16, "reflection_passes": 3,
        "plan_min_complexity": 1,
        "predict_words": 8, "deep_segment_depth": 4, "cognition": True,
    },
}


def runtime_options(mode: Optional[str]) -> Dict[str, Any]:
    """The Ollama `options` block for a power mode — the real machine cost."""
    m = normalize(mode)
    b = _BEHAVIOUR[m]
    return {
        "num_ctx": b["num_ctx"],
        "num_gpu": -1,
        "num_thread": _threads(m),
        "num_predict": b["num_predict"],
        "num_batch": b["num_batch"],
    }


def behaviour(mode: Optional[str]) -> Dict[str, Any]:
    """The reasoning-depth knobs for a power mode."""
    return dict(_BEHAVIOUR[normalize(mode)])


def summary(mode: Optional[str]) -> Dict[str, Any]:
    """Everything a mode implies — for status/UI display."""
    m = normalize(mode)
    ro = runtime_options(m)
    b = behaviour(m)
    return {
        "mode": m,
        "context_tokens": ro["num_ctx"],
        "threads": ro["num_thread"],
        "gpu_layers": "all" if ro["num_gpu"] == -1 else ro["num_gpu"],
        "max_reply_tokens": "unlimited" if ro["num_predict"] == -1
        else ro["num_predict"],
        "tool_rounds": b["max_tool_rounds"],
        "reflection_passes": b["reflection_passes"],
        "auto_plans": b["plan_min_complexity"] <= 2,
    }
