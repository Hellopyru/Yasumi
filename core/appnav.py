"""In-app search & navigation — run a search inside Instagram, WhatsApp, or
email when the user asks, instead of just opening the app and stopping.

Each app gets the most reliable driver available:

  email      → Gmail web search URL (deterministic: a hash-route navigation),
               with a Mail.app AppleScript fallback for non-Gmail users.
  instagram  → a handle-like query opens that profile directly (rock solid);
               a keyword query drives Instagram's search box via Chrome JS.
  whatsapp   → WhatsApp Web's search box via Chrome JS if a tab is open;
               otherwise the WhatsApp desktop app is focused and its search is
               driven with a System Events keystroke (best-effort; needs
               Accessibility permission).

Navigation/search only — this never sends a message, opens no private content
for exfiltration, and performs no destructive action. It drives the app's own
search and leaves the results on screen for the user.

Chrome mechanics (JS-from-AppleScript) are shared with core.instagram; if that
bridge is off we say exactly how to enable it rather than faking success.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from dataclasses import dataclass
from typing import Optional, Tuple
from urllib.parse import quote

from core.instagram import (_CHROME, _chrome_js, _chrome_running, _esc_js,
                            _open_url, _current_url)


_APP_PATTERNS = [
    ("instagram", r"instagram|insta\b|\big\b|the gram"),
    ("whatsapp", r"whats\s?app|\bwa\b"),
    ("email", r"e-?mails?|gmail|inbox|\bmail\b|outlook"),
]

_SEARCH_VERB = r"(?:search(?:\s+for)?|find|look\s*up|lookup|look\s+for|pull\s+up|show\s+me)"
# a SEND/DM request must NOT be treated as a search — that's send_message /
# instagram_dm territory ("message john on whatsapp saying hi")
_SEND_INTENT = re.compile(
    r"\b(?:send|dm|message|msg|text|shoot|ping|write|compose|reply|email)\b"
    r"[^.?!]*\b(?:to|saying|that says?|about)\b"
    r"|\bsaying\b|\bthat says\b", re.I)


def _app_of(text: str) -> Optional[str]:
    for key, pat in _APP_PATTERNS:
        if re.search(r"\b(?:%s)\b" % pat, text, re.I):
            return key
    return None


def route_intent(user_text: str) -> Optional[Tuple[str, dict]]:
    """Parse "search X on instagram", "find X in whatsapp", "search my email
    for X" → ("app_search", {"app":..,"query":..}); else None."""
    t = (user_text or "").strip()
    if len(t) < 6 or "\n" in t:
        return None
    # explicit "close the popup / dismiss any blockers" → clear overlays on
    # whatever tab is in front (no app named)
    if _DISMISS_RE.search(t):
        return ("app_search", {"app": "dismiss", "query": ""})
    app = _app_of(t)
    if not app:
        return None
    # a compose/send request is not a search — don't hijack it
    if _SEND_INTENT.search(t):
        return None
    app_pat = dict(_APP_PATTERNS)[app]
    has_verb = re.search(_SEARCH_VERB, t, re.I) is not None
    has_app_for = re.search(r"(?:%s)\s+for\b" % app_pat, t, re.I) is not None
    # require a genuine search signal so "open whatsapp" / "check instagram"
    # don't misfire into a search
    if not (has_verb or has_app_for):
        return None

    m = re.search(
        _SEARCH_VERB + r"\s+(.+?)\s+(?:on|in|through|inside|using|from)\s+"
        r"(?:my\s+|the\s+)?(?:%s)\b" % app_pat, t, re.I)
    if m:
        return _mk(app, m.group(1))

    m = re.search(
        r"(?:%s\s+)?(?:my\s+|the\s+)?(?:%s)\s+(?:%s\s+)?for\s+(.+)$"
        % (_SEARCH_VERB, app_pat, _SEARCH_VERB), t, re.I)
    if m and m.group(1).strip():
        return _mk(app, m.group(1))

    if has_verb:
        m = re.search(_SEARCH_VERB + r"\s+(.+)$", t, re.I)
        if m:
            q = re.sub(r"\b(?:on|in|through|using|from|my|the)\b\s*(?:%s)\b"
                       % app_pat, "", m.group(1), flags=re.I).strip()
            if q:
                return _mk(app, q)
    return None


def _mk(app: str, query: str) -> Tuple[str, dict]:
    q = _clean_query(query)
    return ("app_search", {"app": app, "query": q})


def _clean_query(q: str) -> str:
    q = (q or "").strip().strip("\"'.,!?").strip()
    # drop trailing app words and filler that leaked into the query
    q = re.sub(r"\s+(?:please|now|for\s+me)\s*$", "", q, flags=re.I)
    q = re.sub(r"^(?:for|about|the)\s+", "", q, flags=re.I)
    return q.strip()


# explicit request to clear whatever popup is on screen
_DISMISS_RE = re.compile(
    r"\b(?:close|dismiss|clear|get\s+rid\s+of|remove|kill|skip)\b[^.?!]{0,20}"
    r"\b(?:pop-?ups?|block(?:ade|er)s?|banners?|overlays?|dialogs?|modals?|"
    r"prompts?|nags?|notifications?)\b"
    r"|\b(?:close|dismiss)\b\s+(?:it|that|this|them|any\s+(?:pop-?ups?|"
    r"blockers?|blockades?))\b", re.I)

# The click decision, as JS, so the live path and the jsc test share ONE
# source of truth. __yDecide(text) -> true only for a SAFE dismiss control.
# It refuses anything that logs in, accepts terms/cookies, allows a
# permission, opens the app, or is a real content action (post/send/follow).
_DECIDE_JS = r"""
function __yDecide(raw){
  var t = (raw||'').replace(/\s+/g,' ').trim();
  if(!t || t.length > 40) return false;
  var DENY = [/log ?in/i, /sign ?in/i, /sign ?up/i, /register/i, /\baccept\b/i,
              /^allow\b/i, /\bagree\b/i, /\benable\b/i, /turn on/i,
              /open( the| in)? app/i, /get( the)? app/i, /download/i,
              /install/i, /^continue$/i, /continue with/i, /use the app/i,
              /^next$/i, /^send$/i, /^post$/i, /^follow$/i, /^share$/i,
              /^save$/i, /^confirm$/i, /^submit$/i, /^yes\b/i, /^ok(ay)?$/i,
              /subscribe/i, /^buy/i, /^pay/i];
  for(var i=0;i<DENY.length;i++){ if(DENY[i].test(t)) return false; }
  var ALLOW = [/^not now$/i, /^not now,? thanks?$/i, /^no,? thanks?$/i,
               /^maybe later$/i, /^later$/i, /^dismiss$/i, /^close$/i,
               /^cancel$/i, /^skip( for now)?$/i, /^reject all$/i,
               /^reject( non.?essential)?$/i, /^decline( all)?$/i, /^deny$/i,
               /^only (allow )?essential/i, /^necessary( cookies)? only$/i,
               /^manage( cookies)?$/i, /^got it$/i, /^continue on web$/i,
               /^stay on web$/i, /^use web( version)?$/i, /^no$/i,
               /^remind me later$/i, /^close and continue$/i];
  for(var j=0;j<ALLOW.length;j++){ if(ALLOW[j].test(t)) return true; }
  return false;
}
"""


def _js_dismiss_one(host_re: Optional[str]) -> str:
    guard = ("if(!%s.test(location.hostname)) return '__WRONG_TAB__';"
             % host_re) if host_re else ""
    return _DECIDE_JS + r"""
(function(){
  %s
  var els = Array.prototype.slice.call(document.querySelectorAll(
    'button, [role=button], a[role=button], [aria-label], svg[aria-label]'));
  for(var i=0;i<els.length;i++){
    var el = els[i];
    var r = el.getBoundingClientRect();
    if(!(el.offsetParent !== null && r.width>2 && r.height>2)) continue;
    var label = (el.getAttribute('aria-label')||'').trim();
    var txt = (el.textContent||'').trim();
    var cand = txt || label;
    if(__yDecide(cand)){
      var target = (el.tagName==='SVG' && el.closest('[role=button],button,a'))
                 || el;
      try { target.click(); } catch(e){ try{ el.click(); }catch(e2){} }
      return (cand||'(x)').slice(0,40);
    }
  }
  var safeCloseText = ["You've reached your daily limit", "Time to close Instagram", "Sleep reminder", "Take a break", "You're in sleep mode"];
  var bodyText = document.body.innerText || '';
  for (var k=0; k<safeCloseText.length; k++) {
    if (bodyText.indexOf(safeCloseText[k]) !== -1) {
      var all = Array.prototype.slice.call(document.querySelectorAll('*'));
      var match = null;
      for (var i=0; i<all.length; i++) {
        if (all[i].innerText === safeCloseText[k]) { match = all[i]; break; }
      }
      if (match) {
        var dlg = match.closest('[role="dialog"]') || match.closest('.x1n2onr6') || document.body;
        // First try to find a button with text "OK"
        var okBtns = Array.prototype.slice.call(dlg.querySelectorAll('button, [role="button"]')).filter(function(b) {
           return b.innerText && b.innerText.trim() === 'OK';
        });
        if (okBtns.length > 0) {
           try { okBtns[0].click(); return 'Closed ' + safeCloseText[k] + ' via OK'; } catch(e){}
        }
        
        // Fallback to SVG Close button
        var svgs = dlg.querySelectorAll('button svg, [role="button"] svg');
        if (svgs.length > 0) {
           var btn = svgs[0].closest('button, [role="button"]');
           if (btn) { try { btn.click(); return 'Closed ' + safeCloseText[k] + ' via SVG'; } catch(e){} }
        }
      }
    }
  }
  return '';
})();
""" % guard


_IG_HANDLE_RE = re.compile(r"^@?[A-Za-z0-9._]{2,30}$")


@dataclass
class NavResult:
    ok: bool
    message: str


def dismiss_blockers(host_re: Optional[str] = None, rounds: int = 4) -> NavResult:
    """Close up to `rounds` stacked dismissable overlays on the active Chrome
    tab (one click per pass, letting the DOM settle between). Never clicks a
    login/accept/allow/open-app control. host_re optionally pins it to one
    site so a mis-focused tab isn't touched."""
    if not _chrome_running():
        return NavResult(False, "Chrome isn't open.")
    closed: list = []
    for _ in range(rounds):
        ok, out = _chrome_js(_js_dismiss_one(host_re))
        if not ok:
            break
        out = out.strip()
        if out == "__WRONG_TAB__":
            return NavResult(False, "That tab isn't the target site.")
        if not out:
            break
        closed.append(out)
        time.sleep(0.4)
    if closed:
        return NavResult(True, "Closed %d popup(s): %s"
                         % (len(closed), ", ".join(closed)))
    return NavResult(True, "No blockers to close.")


def _js_ig_search(query: str) -> str:
    payload = json.dumps(query)
    return r"""
(function(){
  if(!/(^|\.)instagram\.com$/.test(location.hostname)) return '__WRONG_TAB__';
  var q = %s;
  // find the search input (IG opens it in the left nav / search panel)
  var inp = document.querySelector('input[aria-label="Search input"]')
         || document.querySelector('input[placeholder="Search"]')
         || document.querySelector('input[type="text"]');
  if(!inp) return '__NO_SEARCH__';
  inp.focus();
  var setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set;
  setter.call(inp, q);
  inp.dispatchEvent(new Event('input', {bubbles:true}));
  return (inp.value.indexOf(q) !== -1) ? 'OK' : '__FILL_FAILED__';
})();
""" % payload


_IG_HOST = r"/(^|\.)instagram\.com$/"
_WA_HOST = r"/(^|\.)whatsapp\.com$/"
_GMAIL_HOST = r"/(^|\.)google\.com$/"


def search_instagram(query: str) -> NavResult:
    q = query.strip()
    # a handle-like query → open the profile directly (100% reliable)
    if _IG_HANDLE_RE.match(q):
        handle = q.lstrip("@")
        if _open_url("https://www.instagram.com/%s/" % quote(handle)):
            time.sleep(2.0)
            dismiss_blockers(_IG_HOST)   # clear cookie/login/limit overlays
            return NavResult(True, "Opened @%s on Instagram." % handle)
        return NavResult(False, "Couldn't open Chrome.")
    # keyword → open IG and drive the search box
    if not _open_url("https://www.instagram.com/"):
        return NavResult(False, "Couldn't open Chrome.")
    time.sleep(2.0)
    dismiss_blockers(_IG_HOST)   # a modal in front of the search box blocks it
    ok, out = _chrome_js(_js_ig_search(q))
    if ok and out == "OK":
        return NavResult(True, "Searched Instagram for \"%s\" — the matching "
                               "accounts are showing. Tap the one you want."
                               % q)
    if out == "__NO_SEARCH__":
        return NavResult(True, "Opened Instagram. Click the Search icon and I "
                               "can type \"%s\", or search it yourself." % q)
    if out == "__WRONG_TAB__":
        return NavResult(False, "The front Chrome tab isn't Instagram — open "
                                "instagram.com and try again.")
    # JS bridge off / not logged in
    return NavResult(True, "Opened Instagram (couldn't drive the search box: "
                           "%s). Search \"%s\" in the app." % (out, q))


def _js_whatsapp_search(query: str) -> str:
    payload = json.dumps(query)
    return r"""
(function(){
  if(!/(^|\.)whatsapp\.com$/.test(location.hostname)) return '__WRONG_TAB__';
  var q = %s;
  var box = document.querySelector('div[contenteditable="true"][data-tab="3"]')
         || document.querySelector('div[role="textbox"][title*="Search"]')
         || document.querySelector('[data-testid="chat-list-search"]')
         || document.querySelector('div[contenteditable="true"]');
  if(!box) return '__NO_SEARCH__';
  box.focus();
  var ok=false;
  try { window.getSelection().selectAllChildren(box);
        ok = document.execCommand('insertText', false, q); } catch(e){ ok=false; }
  if(!ok || box.textContent.indexOf(q)===-1){
    box.textContent=q;
    box.dispatchEvent(new InputEvent('input',{bubbles:true,data:q,inputType:'insertText'}));
  }
  return (box.textContent.indexOf(q)!==-1) ? 'OK' : '__FILL_FAILED__';
})();
""" % payload


def _whatsapp_tab_open() -> bool:
    """True if a Chrome tab is already on web.whatsapp.com and it's frontmost
    enough to script. Cheap check via the active tab URL."""
    return "web.whatsapp.com" in _current_url()


def search_whatsapp(query: str) -> NavResult:
    q = query.strip()
    # prefer WhatsApp Web if a tab is already there (scriptable, reliable)
    if _chrome_running() and _whatsapp_tab_open():
        dismiss_blockers(_WA_HOST)   # clear "download app"/cookie nags first
        ok, out = _chrome_js(_js_whatsapp_search(q))
        if ok and out == "OK":
            return NavResult(True, "Searched WhatsApp Web for \"%s\" — the "
                                   "matching chats are showing." % q)
        # fall through to desktop app if the web drive failed
    # WhatsApp desktop app: focus it and drive search via System Events.
    # Needs Accessibility permission for the automation; best-effort.
    script = (
        'tell application "WhatsApp" to activate\n'
        'delay 0.6\n'
        'tell application "System Events"\n'
        '  keystroke "f" using command down\n'
        '  delay 0.3\n'
        '  keystroke "%s"\n'
        'end tell' % _esc_js(q).replace("\\n", " "))
    try:
        p = subprocess.run(["osascript", "-e", script],
                           capture_output=True, text=True, timeout=12)
    except Exception as exc:
        return NavResult(False, "Couldn't drive WhatsApp: %s" % exc)
    if p.returncode == 0:
        return NavResult(True, "Opened WhatsApp and searched for \"%s\"." % q)
    err = (p.stderr or "").strip().lower()
    if "not allowed" in err or "assistive" in err or "1002" in err:
        return NavResult(True, "Opened WhatsApp. macOS is blocking me from "
                               "typing into it — grant Accessibility to the "
                               "app running Yasumi (System Settings ▸ Privacy "
                               "& Security ▸ Accessibility), then I can type "
                               "\"%s\" into its search. For now, search it "
                               "yourself." % q)
    # last resort: open WhatsApp Web with a fresh tab so JS can drive it next
    _open_url("https://web.whatsapp.com/")
    return NavResult(True, "Opened WhatsApp Web — search \"%s\" there (I'll "
                           "drive it once it's loaded and logged in)." % q)


def search_email(query: str, provider: str = "gmail") -> NavResult:
    q = query.strip()
    if provider in ("mail", "apple", "applemail"):
        # Mail.app: open it and set its search. AppleScript can't reliably set
        # the toolbar search field, so we activate + keystroke into it.
        script = (
            'tell application "Mail" to activate\n'
            'delay 0.6\n'
            'tell application "System Events"\n'
            '  keystroke "f" using {option down, command down}\n'
            '  delay 0.3\n'
            '  keystroke "%s"\n'
            '  key code 36\n'
            'end tell' % _esc_js(q).replace("\\n", " "))
        try:
            p = subprocess.run(["osascript", "-e", script],
                               capture_output=True, text=True, timeout=12)
            if p.returncode == 0:
                return NavResult(True, "Searched Mail for \"%s\"." % q)
        except Exception:
            pass
        return NavResult(True, "Opened Mail — search \"%s\" (I may need "
                               "Accessibility permission to type for you)." % q)
    # Gmail web: a clean hash-route search — the most reliable email search
    url = "https://mail.google.com/mail/u/0/#search/%s" % quote(q)
    if _open_url(url):
        time.sleep(1.5)
        dismiss_blockers(_GMAIL_HOST)   # cookie/consent interstitials
        return NavResult(True, "Opened Gmail and searched for \"%s\"." % q)
    return NavResult(False, "Couldn't open Chrome for Gmail.")


def app_search(app: str, query: str) -> str:
    """Dispatch a search to the right app driver. Returns a status string."""
    app = (app or "").strip().lower()
    # dismiss-only request: clear popups on the active tab, no search
    if app in ("dismiss", "close", "popup", "blocker"):
        return dismiss_blockers(None).message
    query = _clean_query(query)
    if not query:
        return "What should I search for on %s?" % (app or "the app")
    if app in ("instagram", "insta", "ig"):
        return search_instagram(query).message
    if app in ("whatsapp", "wa"):
        return search_whatsapp(query).message
    if app in ("email", "gmail", "mail", "inbox", "outlook"):
        provider = "mail" if app in ("mail",) else "gmail"
        return search_email(query, provider=provider).message
    return ("I can run searches in Instagram, WhatsApp, and email — which one, "
            "and what for?")
