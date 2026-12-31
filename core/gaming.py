"""Launching games and getting into the right thing inside them.

Two very different problems, solved differently and reported honestly:

ROBLOX — fully solved. Roblox's own omni-search API returns every candidate
experience with its live `playerCount` and `rootPlaceId`, so "play 99 nights
in the forest" is a *data* problem, not a screen-scraping one: rank the
candidates on name similarity, break ties on live players, then launch the
winner through the `roblox://` deep link. Deterministic and checkable.

GEOMETRY DASH — partially solved, and the limit is stated rather than hidden.
The app launches cleanly, but its levels are drawn to a canvas: there is no
API, no accessibility tree, and no readable state. Menu navigation is
therefore sent as keystrokes and CANNOT be verified from outside, so this
module says "I sent these keys, here is a screenshot — check it" instead of
claiming the level is running. Anything else would be a guess dressed as a
fact.
"""

from __future__ import annotations

import difflib
import os
import re
import subprocess
import time
from typing import Any, Dict, List, Optional

import requests

_UA = {"User-Agent": "Mozilla/5.0 (Macintosh) Yasumi/1.0"}
_OMNI = "https://apis.roblox.com/search-api/omni-search"
_TIMEOUT = 12


def _norm(s: str) -> str:
    """Strip emoji/decoration so '[🐝] 99 Nights in the Forest 🔦' compares
    against '99 nights in the forest'."""
    s = re.sub(r"\[[^\]]*\]", " ", s or "")
    s = re.sub(r"[^\w\s]", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip().lower()


def roblox_search(query: str, limit: int = 8) -> Dict[str, Any]:
    """Candidate experiences with live player counts, best match first."""
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "What should I search Roblox for?"}
    try:
        r = requests.get(_OMNI, params={"searchQuery": q, "pageToken": "",
                                        "sessionId": "yasumi"},
                         headers=_UA, timeout=_TIMEOUT)
        data = r.json()
    except Exception as exc:
        return {"ok": False, "error": "Roblox search failed: %s" % exc}

    want = _norm(q)
    out: List[Dict[str, Any]] = []
    for grp in data.get("searchResults") or []:
        for c in grp.get("contents") or []:
            if not c.get("rootPlaceId"):
                continue
            name = str(c.get("name") or "")
            sim = difflib.SequenceMatcher(None, want, _norm(name)).ratio()
            # an exact/contained title is a much stronger signal than fuzz
            if _norm(name) == want:
                sim = 1.0
            elif want and want in _norm(name):
                sim = max(sim, 0.9)
            out.append({
                "name": name,
                "place_id": c.get("rootPlaceId"),
                "universe_id": c.get("universeId"),
                "players": int(c.get("playerCount") or 0),
                "likes": int(c.get("totalUpVotes") or 0),
                "creator": str(c.get("creatorName") or ""),
                "similarity": round(sim, 3),
            })
    if not out:
        return {"ok": False,
                "error": "Roblox returned no experiences for '%s'." % q}

    # Name first; live players only break ties among comparably-named games.
    # (Sorting on players first would hand every query to whatever is
    # trending, which is exactly the wrong answer for a named request.)
    out.sort(key=lambda g: (round(g["similarity"], 2), g["players"]),
             reverse=True)
    return {"ok": True, "query": q, "results": out[:limit]}


def roblox_play(query: str, confirm_margin: float = 0.12) -> Dict[str, Any]:
    """Find the intended experience and launch it.

    Refuses to guess: if the top two candidates are near-identical on name
    similarity AND the leader isn't clearly more popular, it returns them
    for the user to choose instead of picking one.
    """
    found = roblox_search(query, limit=6)
    if not found.get("ok"):
        return found
    res = found["results"]
    top = res[0]

    if len(res) > 1:
        second = res[1]
        close = (top["similarity"] - second["similarity"]) < confirm_margin
        # a 3x player lead is a decisive real-world signal even on a tie
        decisive = top["players"] >= max(1, second["players"]) * 3
        if close and not decisive and top["similarity"] < 0.9:
            return {"ok": False, "ambiguous": True, "results": res[:4],
                    "error": ("More than one Roblox game matches '%s'. Which "
                              "one?" % query)}

    if not _app_installed("Roblox"):
        return {"ok": False,
                "error": "Roblox isn't installed on this Mac."}
    url = "roblox://placeId=%s" % top["place_id"]
    try:
        p = subprocess.run(["open", url], capture_output=True, text=True,
                           timeout=15)
    except Exception as exc:
        return {"ok": False, "error": "Couldn't launch Roblox: %s" % exc}
    if p.returncode != 0:
        return {"ok": False,
                "error": "Roblox refused the launch link: %s"
                         % (p.stderr or "").strip()[:120]}
    return {"ok": True, "launched": top, "url": url,
            "runner_up": (res[1] if len(res) > 1 else None)}


def _app_installed(name: str) -> Optional[str]:
    for base in ("/Applications", os.path.expanduser("~/Applications")):
        path = os.path.join(base, name + ".app")
        if os.path.exists(path):
            return path
    return None


_GD_KEYS = {
    # main menu: the big Play button is reachable with Return
    "open_levels": ["return"],
    "next": ["right"],
    "prev": ["left"],
    "select": ["return"],
    "back": ["escape"],
}


def geometry_dash_play(level: str = "", search: bool = False,
                       screenshot: bool = True) -> Dict[str, Any]:
    """Launch Geometry Dash and try to reach `level`.

    IMPORTANT: the result reports what was ATTEMPTED, never that the level
    is running. Geometry Dash renders to a canvas with no inspectable
    state, so nothing here can confirm a menu actually moved. A screenshot
    is captured so the outcome is checkable by eye instead of asserted.
    """
    app = _app_installed("Geometry Dash")
    if not app:
        return {"ok": False, "error": "Geometry Dash isn't installed."}
    try:
        subprocess.run(["open", "-a", app], capture_output=True, timeout=15)
    except Exception as exc:
        return {"ok": False, "error": "Couldn't launch it: %s" % exc}
    time.sleep(6)   # the game takes a while to reach its menu

    steps: List[str] = ["launched Geometry Dash"]
    idx = _level_index(level)
    if idx is not None:
        _keys(_GD_KEYS["open_levels"])
        steps.append("pressed Play")
        time.sleep(1.5)
        for _ in range(idx):
            _keys(_GD_KEYS["next"])
            time.sleep(0.35)
        steps.append("advanced %d level(s) to reach #%d" % (idx, idx + 1))
        _keys(_GD_KEYS["select"])
        steps.append("selected it")
    elif search and level:
        steps.append("opened the game; in-game level SEARCH needs the online "
                     "levels menu, which I cannot navigate blind")

    shot = ""
    if screenshot:
        shot = os.path.join(os.path.expanduser("~/Desktop"),
                            "yasumi_gd_%s.png" % time.strftime("%H%M%S"))
        try:
            subprocess.run(["screencapture", "-x", shot], timeout=15)
        except Exception:
            shot = ""

    return {"ok": True, "attempted": steps, "screenshot": shot,
            "unverified": True,
            "note": ("Geometry Dash draws to a canvas with no readable "
                     "state, so I can't confirm the menu actually moved — "
                     "check the screenshot. If the keys didn't land, click "
                     "the game window once to focus it and ask again.")}


_MAIN_LEVELS = ["stereo madness", "back on track", "polargeist", "dry out",
                "base after base", "cant let go", "jumper", "time machine",
                "cycles", "xstep", "clutterfunk", "theory of everything",
                "electroman adventures", "clubstep", "electrodynamix",
                "hexagon force", "blast processing", "theory of everything 2",
                "geometrical dominator", "deadlocked", "fingerdash"]


def _level_index(level: str) -> Optional[int]:
    """Main-campaign level -> its 0-based position, else None."""
    t = _norm(level)
    if not t:
        return None
    m = re.match(r"^(?:level\s*)?(\d{1,2})$", t)
    if m:
        n = int(m.group(1))
        return n - 1 if 1 <= n <= len(_MAIN_LEVELS) else None
    for i, name in enumerate(_MAIN_LEVELS):
        if t == name or t in name:
            return i
    return None


def _keys(keys: List[str]) -> None:
    codes = {"return": 36, "right": 124, "left": 123, "escape": 53,
             "space": 49, "down": 125, "up": 126}
    for k in keys:
        code = codes.get(k)
        if code is None:
            continue
        try:
            subprocess.run(
                ["osascript", "-e",
                 'tell application "System Events" to key code %d' % code],
                capture_output=True, timeout=6)
        except Exception:
            pass
