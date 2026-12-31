"""Reading what came IN — recent messages and notifications.

The messaging tools so far only send. This reads: the latest message from
each conversation on the web apps you're already logged into (Instagram,
WhatsApp, Discord, Messenger), plus macOS Notification Centre and iMessage.

Two very different access paths, and the difference matters:

  * WEB APPS (Instagram/WhatsApp/Discord/Messenger) — scraped out of the
    Chrome tab via AppleScript-injected JS. Works right now, needs nothing
    but a logged-in tab. Fragile against markup redesigns, so every reader
    degrades to "couldn't read it" rather than inventing a message.

  * LOCAL DATABASES (iMessage chat.db, Notification Centre) — these are
    real SQLite files, far more reliable than scraping, but macOS gates
    them behind FULL DISK ACCESS, which no API can grant. Without it the
    open fails; we detect that specific case and tell the user exactly
    which toggle to flip instead of reporting an empty inbox.

Nothing here ever fabricates a message: an unreadable source returns an
explicit error string, never a plausible-looking blank.
"""

from __future__ import annotations

import json
import os
import sqlite3
from typing import Any, Dict, List, Optional

_CHAT_DB = os.path.expanduser("~/Library/Messages/chat.db")
_NOTIF_DB = os.path.expanduser(
    "~/Library/Group Containers/group.com.apple.usernoted/db2/db")

_WEB = {
    "instagram": "instagram.com",
    "whatsapp": "web.whatsapp.com",
    "discord": "discord.com",
    "messenger": "messenger.com",
}

_FDA_HINT = ("macOS blocks this behind Full Disk Access, which no app can "
             "grant itself. Open System Settings ▸ Privacy & Security ▸ Full "
             "Disk Access and enable it for the app running Yasumi (Python, "
             "or Terminal if you launched it there), then try again.")


def _js_conversations() -> str:
    """Extract [{name, preview, time, unread}] from a chat web app.

    Deliberately structural rather than class-based: it looks for rows whose
    LAST line is a relative timestamp ("3m", "2h", "now"), which is how every
    one of these apps renders a conversation list. Class names change every
    redesign; that shape does not.
    """
    return r"""
(function(){
  var rows=[].slice.call(document.querySelectorAll(
      'div[role="listitem"], div[role="row"], div[role="button"], li'));
  var out=[], seen={};
  for(var i=0;i<rows.length;i++){
    var txt=(rows[i].innerText||'').trim();
    if(!txt || txt.length<3 || txt.length>300) continue;
    var lines=txt.split('\n').map(function(s){return s.trim();}).filter(Boolean);
    if(lines.length<2) continue;
    var last=lines[lines.length-1];
    if(!/^(now|\d+\s*(s|m|h|d|w|min|mins|hour|hours|day|days)?)$/i.test(last)) continue;
    var name=lines[0];
    if(seen[name]) continue;
    seen[name]=1;
    var body=lines.slice(1, lines.length-1)
                  .filter(function(s){return s!=='·';}).join(' ');
    out.push({name:name, preview:body, time:last,
              unread:/unread|new message/i.test(txt)});
    if(out.length>=25) break;
  }
  return JSON.stringify(out);
})();
"""


def _js_thread(limit: int) -> str:
    """Recent messages in the OPEN conversation, newest last."""
    return r"""
(function(){
  var main=document.querySelector('div[role="main"]')||document.body;
  var txt=(main.innerText||'').split('\n').map(function(s){return s.trim();})
          .filter(function(s){return s && s!=='·';});
  return JSON.stringify(txt.slice(-%d));
})();
""" % max(1, int(limit) * 3)


def read_web(service: str, limit: int = 10) -> Dict[str, Any]:
    """Conversation list for a logged-in web chat app."""
    host = _WEB.get((service or "").strip().lower())
    if not host:
        return {"ok": False,
                "error": "I can read: %s." % ", ".join(sorted(_WEB))}
    try:
        from core.appnav import _chrome_running, _chrome_js_in_tab
    except Exception:
        from core.appnav import _chrome_running          # type: ignore
        _chrome_js_in_tab = None                          # type: ignore
    if not _chrome_running():
        return {"ok": False, "error": "Chrome isn't open."}
    ok, raw = _tab_js(host, _js_conversations())
    if not ok:
        return {"ok": False,
                "error": "No logged-in %s tab is open in Chrome (%s)."
                         % (service, raw[:80])}
    try:
        rows = json.loads(raw) if raw and raw.strip().startswith("[") else []
    except Exception:
        rows = []
    if not rows:
        return {"ok": False,
                "error": ("Couldn't read the %s conversation list — the page "
                          "may still be loading, or its layout changed."
                          % service)}
    return {"ok": True, "service": service, "conversations": rows[:limit]}


def read_web_thread(service: str, limit: int = 12) -> Dict[str, Any]:
    """The currently-open conversation's recent lines."""
    host = _WEB.get((service or "").strip().lower())
    if not host:
        return {"ok": False, "error": "Unknown service '%s'." % service}
    ok, raw = _tab_js(host, _js_thread(limit))
    if not ok:
        return {"ok": False, "error": "No %s tab open in Chrome." % service}
    try:
        lines = json.loads(raw) if raw and raw.strip().startswith("[") else []
    except Exception:
        lines = []
    if not lines:
        return {"ok": False, "error": "No open conversation to read."}
    return {"ok": True, "service": service, "lines": lines}


def _tab_js(host_substr: str, js: str):
    """Run JS in the FIRST Chrome tab whose URL contains host_substr.

    Uses instagram._esc_js: AppleScript string literals cannot contain real
    newlines, and collapsing them to spaces silently comments out everything
    after a `//` — that exact bug is documented there.
    """
    import subprocess
    from core.instagram import _esc_js
    script = (
        'tell application "Google Chrome"\n'
        '  repeat with w in windows\n'
        '    repeat with t in tabs of w\n'
        '      if (URL of t) contains "%s" then\n'
        '        return execute t javascript "%s"\n'
        '      end if\n'
        '    end repeat\n'
        '  end repeat\n'
        '  return "__NO_TAB__"\n'
        'end tell' % (host_substr, _esc_js(js)))
    try:
        p = subprocess.run(["osascript", "-e", script],
                           capture_output=True, text=True, timeout=20)
    except Exception as exc:
        return False, str(exc)
    out = (p.stdout or "").strip()
    if p.returncode != 0 or out == "__NO_TAB__" or not out:
        return False, (p.stderr or out or "no tab").strip()
    return True, out


def _ro(path: str):
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    return sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=3)


def read_imessage(limit: int = 10) -> Dict[str, Any]:
    """Most recent iMessage/SMS, newest first."""
    try:
        con = _ro(_CHAT_DB)
    except Exception:
        return {"ok": False, "error": "Can't open the Messages database. "
                                      + _FDA_HINT, "needs": "full_disk_access"}
    try:
        # Apple epoch is 2001-01-01; date is ns since then on modern macOS
        rows = con.execute("""
            SELECT COALESCE(h.id,'(unknown)'),
                   COALESCE(m.text,''),
                   m.is_from_me,
                   datetime(m.date/1000000000 + 978307200,'unixepoch','localtime')
            FROM message m LEFT JOIN handle h ON m.handle_id = h.ROWID
            WHERE COALESCE(m.text,'') <> ''
            ORDER BY m.date DESC LIMIT ?""", (max(1, limit),)).fetchall()
        con.close()
    except Exception as exc:
        return {"ok": False, "error": "Messages DB unreadable: %s" % exc}
    return {"ok": True, "service": "imessage",
            "messages": [{"from": ("me" if r[2] else r[0]), "text": r[1],
                          "when": r[3]} for r in rows]}


def read_notifications(limit: int = 15) -> Dict[str, Any]:
    """Recent macOS Notification Centre entries."""
    try:
        con = _ro(_NOTIF_DB)
    except Exception:
        return {"ok": False, "error": "Can't open Notification Centre. "
                                      + _FDA_HINT, "needs": "full_disk_access"}
    try:
        rows = con.execute("""
            SELECT app.identifier, r.data,
                   datetime(r.delivered_date + 978307200,'unixepoch','localtime')
            FROM record r JOIN app ON r.app_id = app.app_id
            ORDER BY r.delivered_date DESC LIMIT ?""",
            (max(1, limit),)).fetchall()
        con.close()
    except Exception as exc:
        return {"ok": False, "error": "Notification DB unreadable: %s" % exc}
    out: List[Dict[str, Any]] = []
    for ident, blob, when in rows:
        title, body = _plist_titles(blob)
        out.append({"app": ident, "title": title, "body": body, "when": when})
    return {"ok": True, "notifications": out}


def _plist_titles(blob: Any):
    """Pull titl/body out of a binary-plist notification payload."""
    try:
        import plistlib
        d = plistlib.loads(bytes(blob))
        req = d.get("req") or {}
        return (str(req.get("titl") or "")[:120],
                str(req.get("body") or "")[:200])
    except Exception:
        # last resort: scrape printable runs so a payload change still shows
        try:
            import re
            txt = " ".join(re.findall(rb"[ -~]{5,}", bytes(blob))[:4]
                           ).decode("ascii", "ignore")
            return (txt[:120], "")
        except Exception:
            return ("(unreadable)", "")


def _js_find_video() -> str:
    """Locate the most recent playable video in the open conversation.

    Instagram/WhatsApp DMs render video three different ways, so all three
    are handled: a real <video> element; a shared reel/post that is a link
    needing a click to open; and a poster image behind a play overlay.
    Returns a small JSON verdict — never guesses.
    """
    return r"""
(function(){
  var vids=[].slice.call(document.querySelectorAll('video'))
             .filter(function(v){var r=v.getBoundingClientRect();
                                 return r.width>40 && r.height>40;});
  if(vids.length) return JSON.stringify({kind:'video', count:vids.length});
  var shares=[].slice.call(document.querySelectorAll('a[href]'))
      .filter(function(a){var h=a.getAttribute('href')||'';
        // a SHARED post has an id: /reel/ABC123/ or /p/ABC123/ — the bare
        // /reels/ nav link matched before and made us click our own sidebar
        return /\/(reel|p)\/[A-Za-z0-9_-]{5,}/.test(h);});
  if(shares.length) return JSON.stringify(
      {kind:'share', count:shares.length,
       href:shares[shares.length-1].getAttribute('href')});
  // ONLY genuine playback affordances. Matching [aria-label*="Video"]
  // also matched Instagram's "Video call" button in the DM header — a
  // click there would place a REAL CALL to the person. Never match
  // anything call-related.
  var plays=[].slice.call(document.querySelectorAll('[aria-label]'))
      .filter(function(e){
        var l=(e.getAttribute('aria-label')||'');
        if(/call|audio|phone/i.test(l)) return false;
        if(!/^play\b|\bplay video\b/i.test(l.trim())) return false;
        var r=e.getBoundingClientRect();
        return r.width>20 && r.height>20;});
  if(plays.length) return JSON.stringify({kind:'overlay', count:plays.length});
  return JSON.stringify({kind:'none'});
})();
"""


def _js_play_video() -> str:
    """Play the LAST (most recent) video and report real playback state.

    Verification is the point: a click that silently does nothing must not
    be reported as playing, so we read back paused/currentTime rather than
    trusting the click.
    """
    return r"""
(function(){
  var vids=[].slice.call(document.querySelectorAll('video'))
             .filter(function(v){var r=v.getBoundingClientRect();
                                 return r.width>40 && r.height>40;});
  if(!vids.length){
    var ov=[].slice.call(document.querySelectorAll('[aria-label]'))
      .filter(function(e){var l=(e.getAttribute('aria-label')||'');
        return !/call|audio|phone/i.test(l) && /^play\b/i.test(l.trim());});
    if(ov.length){ try{ ov[ov.length-1].click(); }catch(e){} 
      return JSON.stringify({clicked:'overlay'}); }
    return JSON.stringify({error:'no video element'});
  }
  var v=vids[vids.length-1];
  try{ v.scrollIntoView({block:'center'}); }catch(e){}
  v.muted=false;
  var before=v.currentTime;
  var p=v.play();
  if(p && p.catch) p.catch(function(){});
  return JSON.stringify({started:true, paused_before:v.paused,
                         t_before:before, duration:v.duration||0});
})();
"""


def _js_playback_state() -> str:
    return r"""
(function(){
  var vids=[].slice.call(document.querySelectorAll('video'))
             .filter(function(v){var r=v.getBoundingClientRect();
                                 return r.width>40 && r.height>40;});
  if(!vids.length) return JSON.stringify({playing:false, reason:'no video'});
  var v=vids[vids.length-1];
  return JSON.stringify({playing:!v.paused, t:v.currentTime,
                         duration:v.duration||0, muted:v.muted,
                         ended:v.ended});
})();
"""


def play_video(service: str = "instagram", person: str = "",
               open_thread: bool = True) -> Dict[str, Any]:
    """Open `person`'s conversation and play the latest video they sent.

    Returns a verdict grounded in the page's own playback state: `playing`
    is True only when the <video> reports paused=false AND its currentTime
    has actually advanced between two samples. A click that did nothing is
    reported as a failure, not a success.
    """
    import time as _t
    host = _WEB.get((service or "instagram").strip().lower())
    if not host:
        return {"ok": False, "error": "I can play video from: %s."
                                      % ", ".join(sorted(_WEB))}

    if open_thread and person and host == "instagram.com":
        opened = _open_conversation(person)
        if not opened.get("ok"):
            return opened
        _t.sleep(3)

    ok, raw = _tab_js(host, _js_find_video())
    if not ok:
        return {"ok": False, "error": "No %s tab open in Chrome." % service}
    try:
        found = json.loads(raw)
    except Exception:
        found = {"kind": "none"}

    if found.get("kind") == "none":
        return {"ok": False,
                "error": ("I couldn't find a video in that conversation. It "
                          "may be further up the history, or the attachment "
                          "is a photo rather than a video.")}

    # a shared reel/post is a link — open it so it becomes a real <video>
    if found.get("kind") == "share":
        _tab_js(host, "(function(){var a=[].slice.call(document."
                      "querySelectorAll('a[href]')).filter(function(x){"
                      "return /\\/(reel|p)\\/[A-Za-z0-9_-]{5,}/.test("
                      "x.getAttribute('href')||'');});"
                      "if(a.length){a[a.length-1].click();return 'opened';}"
                      "return 'none';})();")
        _t.sleep(4)

    ok, raw = _tab_js(host, _js_play_video())
    if not ok:
        return {"ok": False, "error": "Couldn't reach the player: %s" % raw[:80]}

    # sample twice: playing means paused==false AND the clock moved
    _t.sleep(1.2)
    ok1, s1 = _tab_js(host, _js_playback_state())
    _t.sleep(1.5)
    ok2, s2 = _tab_js(host, _js_playback_state())
    try:
        a, b = json.loads(s1), json.loads(s2)
    except Exception:
        return {"ok": False, "error": "Couldn't read playback state."}

    advanced = (b.get("t", 0) or 0) > (a.get("t", 0) or 0)
    playing = bool(b.get("playing")) and (advanced or bool(b.get("ended")))
    if playing:
        return {"ok": True, "playing": True, "kind": found.get("kind"),
                "position": round(b.get("t", 0), 1),
                "duration": round(b.get("duration", 0), 1)}
    return {"ok": False, "playing": False,
            "error": ("I opened the video but it isn't playing — the browser "
                      "may have blocked autoplay. Click it once in Chrome and "
                      "it'll run."),
            "state": b}


def _open_conversation(person: str) -> Dict[str, Any]:
    """Click the DM row whose name matches `person` (substring, case-insens)."""
    safe = json.dumps(str(person or ""))
    js = ("(function(){var q=%s.toLowerCase();"
          "var rows=[].slice.call(document.querySelectorAll("
          "'div[role=\"button\"], div[role=\"listitem\"]'));"
          "for(var i=0;i<rows.length;i++){"
          "var t=(rows[i].innerText||'').toLowerCase();"
          "if(t.indexOf(q)!==-1){rows[i].click();return 'ok';}}"
          "return 'notfound';})();" % safe)
    ok, out = _tab_js("instagram.com", js)
    if not ok:
        return {"ok": False, "error": "No Instagram tab open in Chrome."}
    if "notfound" in (out or ""):
        return {"ok": False,
                "error": ("I can't see a conversation with '%s' in your DM "
                          "list. Open it once and I'll take it from there."
                          % person)}
    return {"ok": True}
