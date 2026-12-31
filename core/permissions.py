"""Yasumi's permission granter — macOS gives no API to silently grant TCC
(Transparency, Consent & Control) permissions; a human click is always
required. What we CAN do programmatically:

  1. Turn on every in-app capability gate (config.yaml `capabilities`).
  2. Proactively *trigger* the system's native Allow/Deny dialogs instead
     of waiting for a real task to hit a silent permission wall — so the
     user sees one clear prompt per permission instead of confusing tool
     failures later.
  3. Deep-link straight to the right System Settings pane for the one
     permission macOS truly cannot prompt for (Full Disk Access).

A dialog only appears while a permission is "not yet decided" — once the
user has clicked Allow or Deny it never reappears here (they'd have to
flip it in Settings themselves), so calling this at every startup is
harmless and idempotent.

Public API (never raises):
    check()        -> dict  — best-effort current status
    request_all()  -> dict  — fires every prompt we can, returns new status
    open_pane(key) -> bool  — opens a System Settings privacy pane
"""

from __future__ import annotations

import subprocess
from typing import Any, Dict, Optional

try:
    import Quartz
except Exception:
    Quartz = None

try:
    import ApplicationServices as _AS
except Exception:
    _AS = None

# apps we poke to elicit the per-app Automation (Apple Events) dialog —
# System Events/Finder are always running, so poking them has no side
# effect; everything else is only poked if the user already has it open,
# so "Grant all" never launches an app just to ask for its permission.
# This list covers every app tools.py/run_applescript can already drive,
# so one click front-loads as many of macOS's per-app consent dialogs as
# will possibly come up, instead of surfacing them one at a time mid-task.
_ALWAYS_ON_TARGETS = ["System Events", "Finder"]
_IF_RUNNING_TARGETS = [
    "Spotify", "Music", "Safari", "Mail", "Calendar", "Contacts", "Notes",
    "Reminders", "Terminal", "Photos", "Microsoft Word", "Microsoft Excel",
    "Microsoft PowerPoint",
]

_PANE_KEYS = {
    "accessibility": "Privacy_Accessibility",
    "screen_recording": "Privacy_ScreenCapture",
    "automation": "Privacy_Automation",
    "full_disk_access": "Privacy_AllFiles",
    "microphone": "Privacy_Microphone",
}


def _esc(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _osascript(script: str, timeout: float = 4.0) -> bool:
    try:
        proc = subprocess.run(["osascript", "-e", script],
                              capture_output=True, text=True, timeout=timeout)
        return proc.returncode == 0
    except Exception:
        return False


def _app_running(app: str) -> bool:
    try:
        proc = subprocess.run(
            ["osascript", "-e", 'application "%s" is running' % _esc(app)],
            capture_output=True, text=True, timeout=3)
        return proc.returncode == 0 and proc.stdout.strip().lower() == "true"
    except Exception:
        return False


def _accessibility_trusted() -> Optional[bool]:
    if _AS is None:
        return None
    try:
        return bool(_AS.AXIsProcessTrusted())
    except Exception:
        return None


def _screen_recording_granted() -> Optional[bool]:
    if Quartz is None or not hasattr(Quartz, "CGPreflightScreenCaptureAccess"):
        return None
    try:
        return bool(Quartz.CGPreflightScreenCaptureAccess())
    except Exception:
        return None


def check() -> Dict[str, Any]:
    """Best-effort snapshot of what's granted. Never raises.

    Automation has no readable preflight API on macOS, so its entries are
    always null ("unknown until requested") rather than a guess.
    """
    try:
        return {
            "accessibility": _accessibility_trusted(),
            "screen_recording": _screen_recording_granted(),
            "automation": {app: None for app in
                          (_ALWAYS_ON_TARGETS + _IF_RUNNING_TARGETS)},
            "full_disk_access": None,
        }
    except Exception:
        return {"accessibility": None, "screen_recording": None,
                "automation": {}, "full_disk_access": None}


def request_all() -> Dict[str, Any]:
    """Fire every prompt we can trigger programmatically. Never raises.

    Returns {"requested": [...], "already_granted": [...], "status": {...}}.
    """
    requested = []
    already = []

    try:
        if _AS is not None:
            if _accessibility_trusted():
                already.append("accessibility")
            else:
                try:
                    opts = {_AS.kAXTrustedCheckOptionPrompt: True}
                    _AS.AXIsProcessTrustedWithOptions(opts)
                    requested.append("accessibility")
                except Exception:
                    pass
    except Exception:
        pass

    try:
        if Quartz is not None and hasattr(Quartz, "CGRequestScreenCaptureAccess"):
            if _screen_recording_granted():
                already.append("screen_recording")
            else:
                try:
                    Quartz.CGRequestScreenCaptureAccess()
                    requested.append("screen_recording")
                except Exception:
                    pass
    except Exception:
        pass

    for app in _ALWAYS_ON_TARGETS:
        script = 'tell application "%s" to return name' % _esc(app)
        if _osascript(script):
            requested.append("automation:" + app)

    for app in _IF_RUNNING_TARGETS:
        try:
            if _app_running(app):
                script = 'tell application "%s" to return name' % _esc(app)
                if _osascript(script):
                    requested.append("automation:" + app)
        except Exception:
            pass

    return {
        "requested": requested,
        "already_granted": already,
        "status": check(),
        "note": ("macOS requires a human click on each Allow/Deny dialog — "
                 "this cannot be automated further. Full Disk Access has no "
                 "prompt API at all; grant it manually if a tool needs it."),
    }


def open_pane(key: str) -> bool:
    """Open System Settings to a specific privacy pane. Never raises."""
    pane = _PANE_KEYS.get(str(key or "").strip().lower())
    if not pane:
        return False
    try:
        proc = subprocess.run(
            ["open", "x-apple.systempreferences:com.apple.preference.security?" + pane],
            capture_output=True, text=True, timeout=5)
        return proc.returncode == 0
    except Exception:
        return False
