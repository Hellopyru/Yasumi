"""Controlling media that is already playing — seek, play, pause.

"Play the Markiplier video and jump to 11:29, then pause" decomposes into
two very different problems:

  * finding/opening the video     — core/player.py already does this
  * CONTROLLING it once it's open — this module

Anything rendered as an HTML5 <video> (YouTube, Instagram, most of the web)
exposes currentTime/play()/pause() directly, so control is exact rather than
a simulated click: we set the clock, then read it back to confirm. A seek
that silently failed is reported as a failure.

Deliberately NOT attempted: games rendered to a canvas or a native window
(Roblox worlds, Geometry Dash levels). They expose no inspectable state, so
any "click at these pixels" automation cannot verify it did the right thing
— exactly the pattern that produces confident false success. See
`can_control()` for what is and isn't supported.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, Optional


def _tab_js(host: str, js: str):
    from core.inbox import _tab_js as run
    return run(host, js)


_TS = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})$")


def parse_timestamp(text: str) -> Optional[int]:
    """'11:29' -> 689, '1:02:03' -> 3723, '90' -> 90, '90s' -> 90."""
    t = (text or "").strip().lower().rstrip("s")
    if not t:
        return None
    m = _TS.match(t)
    if m:
        h = int(m.group(1) or 0)
        return h * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    if t.isdigit():
        return int(t)
    return None


def _js_state() -> str:
    return r"""
(function(){
  var v=[].slice.call(document.querySelectorAll('video'))
        .filter(function(x){var r=x.getBoundingClientRect();
                            return r.width>80 && r.height>60;});
  if(!v.length) return JSON.stringify({found:false});
  var x=v[0];
  return JSON.stringify({found:true, paused:x.paused, t:x.currentTime,
                         duration:x.duration||0, muted:x.muted,
                         title:(document.title||'').slice(0,90)});
})();
"""


def _js_apply(action: str, seconds: Optional[int]) -> str:
    seek = "" if seconds is None else (
        "try{x.currentTime=%d;}catch(e){}" % int(seconds))
    verb = {"play": "try{var p=x.play(); if(p&&p.catch)p.catch(function(){});}catch(e){}",
            "pause": "try{x.pause();}catch(e){}",
            "stop": "try{x.pause(); x.currentTime=0;}catch(e){}",
            "seek": ""}.get(action, "")
    return r"""
(function(){
  var v=[].slice.call(document.querySelectorAll('video'))
        .filter(function(x){var r=x.getBoundingClientRect();
                            return r.width>80 && r.height>60;});
  if(!v.length) return JSON.stringify({found:false});
  var x=v[0];
  %s
  %s
  return JSON.stringify({found:true, paused:x.paused, t:x.currentTime});
})();
""" % (seek, verb)


def control(action: str = "play", at: str = "", host: str = "youtube.com"
            ) -> Dict[str, Any]:
    """play | pause | stop | seek — optionally at a timestamp like '11:29'.

    Verifies against the player's own state: a seek must land near the
    requested second, and play/pause must actually change `paused`.
    """
    action = (action or "play").strip().lower()
    if action not in ("play", "pause", "stop", "seek"):
        return {"ok": False, "error": "I can play, pause, stop or seek."}
    seconds = parse_timestamp(at) if at else None
    if at and seconds is None:
        return {"ok": False,
                "error": "I couldn't read '%s' as a timestamp — use 11:29 or "
                         "1:02:03 or a number of seconds." % at}

    ok, raw = _tab_js(host, _js_state())
    if not ok:
        return {"ok": False,
                "error": "No %s tab is open in Chrome." % host}
    try:
        before = json.loads(raw)
    except Exception:
        before = {"found": False}
    if not before.get("found"):
        return {"ok": False,
                "error": "That tab has no video player on it right now."}

    if seconds is not None and seconds > (before.get("duration") or 0) > 0:
        return {"ok": False,
                "error": ("%s is past the end of this video (%s long)."
                          % (at, _fmt(before["duration"])))}

    ok, raw = _tab_js(host, _js_apply(action, seconds))
    if not ok:
        return {"ok": False, "error": "Couldn't reach the player."}

    time.sleep(1.1)
    ok, raw = _tab_js(host, _js_state())
    try:
        after = json.loads(raw)
    except Exception:
        return {"ok": False, "error": "Couldn't read the player back."}

    # verify against what was actually asked for
    if seconds is not None and abs((after.get("t") or 0) - seconds) > 3:
        return {"ok": False,
                "error": ("The seek didn't take — the player is at %s, not %s."
                          % (_fmt(after.get("t", 0)), _fmt(seconds)))}
    if action == "play" and after.get("paused"):
        return {"ok": False,
                "error": ("It's still paused — Chrome may be blocking "
                          "autoplay. Click the video once and try again.")}
    if action in ("pause", "stop") and not after.get("paused"):
        return {"ok": False, "error": "It didn't pause."}

    return {"ok": True, "action": action,
            "position": round(after.get("t", 0), 1),
            "duration": round(after.get("duration", 0) or
                              before.get("duration", 0), 1),
            "paused": bool(after.get("paused")),
            "title": before.get("title", "")}


def _fmt(sec: float) -> str:
    sec = int(sec or 0)
    h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
    return ("%d:%02d:%02d" % (h, m, s)) if h else ("%d:%02d" % (m, s))


def can_control(target: str) -> Dict[str, Any]:
    """Honest capability answer for a named app/game.

    Exists so the assistant can say "I can't drive that reliably" instead of
    flailing at a game canvas and reporting success it cannot verify.
    """
    t = (target or "").strip().lower()
    web_video = ("youtube", "instagram", "vimeo", "twitch", "netflix",
                 "spotify web", "soundcloud")
    if any(k in t for k in web_video):
        return {"supported": True, "how": "html5",
                "note": "Full control: play, pause, stop and exact seeking."}
    if "roblox" in t:
        return {"supported": "partial", "how": "launch",
                "note": ("I can open Roblox and launch a specific experience "
                         "by searching the Roblox catalogue (matching on name "
                         "and live player count). Once the 3D world is "
                         "running I cannot act inside it — it draws to a "
                         "canvas with no state I can read or verify.")}
    if "geometry dash" in t or "minecraft" in t or "steam" in t:
        return {"supported": False, "how": None,
                "note": ("I can launch it, but I can't navigate menus or "
                         "pick levels inside it: the game renders to a canvas "
                         "with no inspectable state, so I'd be sending blind "
                         "clicks and could not tell you whether they worked.")}
    return {"supported": "unknown", "how": None,
            "note": "I can open it; in-app control depends on whether it "
                    "exposes scripting or an HTML5 player."}
