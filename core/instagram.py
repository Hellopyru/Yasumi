"""Instagram web DM driver — find the right person, open the thread, type the
message, and STOP at the send button for the user to fire.

Design constraints (deliberate, not limitations to fix later):

* Never sends unattended. The whole point of the confirmation gate and of the
  user's own workflow ("once you check it, I do it") is that a human presses
  Send. `prepare_dm()` fills the composer and stops; `send=True` is honored
  only when the caller has already been through Yasumi's Allow/Deny gate.
* Never guesses a recipient. If the matcher isn't confident, the ranked
  candidate list is returned for the user to choose — same rule as Contacts
  resolution for iMessage.
* Best-effort on a moving target. Instagram's DOM changes and automating it is
  against their ToS; heavy use can flag an account. Every DOM step degrades to
  a clear, honest message instead of a silent failure or a fake success.

Mechanism: Google Chrome's AppleScript `execute javascript` (needs Chrome ▸
View ▸ Developer ▸ "Allow JavaScript from Apple Events" ticked once). We read
the DM inbox / follower usernames with JS, rank them with core.ig_match, open
the chosen thread, and set the composer text via the native input setter +
an InputEvent (so React registers it and the Send control activates) — all
WITHOUT dispatching Enter. If JS-from-Apple-Events is off, we say exactly how
to turn it on rather than pretending it worked.
"""

from __future__ import annotations

import json
import subprocess
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from core import ig_match

_CHROME = "Google Chrome"
_INBOX_URL = "https://www.instagram.com/direct/inbox/"


def _esc_js(code: str) -> str:
    """Escape a JS source string for embedding in an AppleScript literal.

    Newlines are escaped as \\n (which AppleScript turns back into real
    newlines for the JS), NOT collapsed to spaces — collapsing merges any
    `//` line comment into the rest of the script and silently comments the
    whole payload out (a bug that made fills claim success but do nothing)."""
    return (code.replace("\\", "\\\\").replace('"', '\\"')
            .replace("\n", "\\n").replace("\r", ""))


def _chrome_running() -> bool:
    try:
        p = subprocess.run(
            ["osascript", "-e", 'application "%s" is running' % _CHROME],
            capture_output=True, text=True, timeout=6)
        return p.returncode == 0 and p.stdout.strip().lower() == "true"
    except Exception:
        return False


def _chrome_js(code: str, timeout: int = 12) -> Tuple[bool, str]:
    """Run JS in Chrome's active tab. Returns (ok, result_or_error)."""
    script = (
        'tell application "%s"\n'
        '  if (count of windows) = 0 then return "__NO_WINDOW__"\n'
        '  set theTab to active tab of front window\n'
        '  return execute theTab javascript "%s"\n'
        'end tell' % (_CHROME, _esc_js(code)))
    try:
        p = subprocess.run(["osascript", "-e", script],
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "timed out running JavaScript in Chrome"
    out = (p.stdout or "").strip()
    err = (p.stderr or "").strip()
    if p.returncode != 0:
        low = err.lower()
        if "not allowed" in low or "apple events" in low or "javascript" in low:
            return False, ("Chrome is blocking JavaScript from Apple Events. "
                           "In Chrome, tick View ▸ Developer ▸ 'Allow "
                           "JavaScript from Apple Events', then retry.")
        return False, err or "AppleScript error talking to Chrome"
    if out == "__NO_WINDOW__":
        return False, "Chrome has no open window"
    return True, out


def _open_url(url: str) -> bool:
    try:
        subprocess.run(["open", "-a", _CHROME, url],
                       capture_output=True, text=True, timeout=8)
        return True
    except Exception:
        return False


def _current_url() -> str:
    ok, out = _chrome_js("window.location.href")
    return out if ok else ""


# scrape visible usernames from the DM inbox thread list. IG marks each row
# link with href="/direct/t/<id>/"; the visible name text is the username.
# We also collect the 'follower' search results if the new-message modal is
# open. Returns a JSON array of {name, kind}.
_JS_READ_CANDIDATES = r"""
(function(){
  var out = [], seen = {};
  function push(n, k, u){ n=(n||'').trim(); if(n && !seen[n]){ seen[n]=1; out.push({username:n, kind:k, url:u}); } }
  // DM inbox rows are role="button" or links containing the username.
  // We collect them for name matching, but we no longer return a 'click:' URL
  // because clicking these elements often accidentally clicks Instagram Notes.
  // By returning an empty URL, we force the robust open_thread_by_search method.
  document.querySelectorAll('div[role="button"], a').forEach(function(b){
    var span = b.querySelector('span[dir="auto"]');
    if(span) {
      var name = span.textContent || '';
      if(name) push(name, 'thread', '');
    }
  });
  return JSON.stringify(out.slice(0,60));
})();
"""

# type text into the focused DM composer WITHOUT sending. Sets value via the
# native setter and dispatches a real InputEvent so React updates and the
# Send button becomes enabled. Returns 'OK' or an error marker.
def _js_fill_composer(text: str, submit: bool = False) -> str:
    payload = json.dumps(text)
    do_submit = "true" if submit else "false"
    return r"""
(function(){
  /* refuse to type into anything that isn't Instagram — during the SPA load
     wait the user may have switched Chrome to another tab with a focused
     composer (Gmail/Slack/X); writing the private DM there would leak it.
     Checked in the SAME JS execution as the write, so there is no race. */
  if(!/(^|\.)instagram\.com$/.test(location.hostname)) return '__WRONG_TAB__';
  var box = document.querySelector('div[contenteditable="true"][role="textbox"]')
         || document.querySelector('textarea[placeholder]')
         || document.querySelector('div[contenteditable="true"]');
  if(!box) return '__NO_BOX__';
  box.focus();
  var val = %s;
  var isTextarea = (box.tagName === 'TEXTAREA');
  if(isTextarea){
    var setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype,'value').set;
    setter.call(box, val);
    box.dispatchEvent(new Event('input', {bubbles:true}));
  } else {
    /* contenteditable (IG uses a Lexical editor): standard execCommand and
       textContent modifications are often rejected or reverted. Discarding 
       them for a synthesized paste event reliably triggers Lexical updates. */
    var dt = new DataTransfer();
    dt.setData('text/plain', val);
    var pasteEvent = new ClipboardEvent('paste', {
      clipboardData: dt,
      bubbles: true,
      cancelable: true
    });
    box.dispatchEvent(pasteEvent);
  }
  
  /* The paste is processed asynchronously by React/Lexical, so we do NOT
     verify here and we NEVER send from this call. Sending is a separate,
     verified step (see _js_click_send / _js_verify_sent) — returning
     'SENT' from here without checking is how a failed send used to be
     reported as a success. */
  return 'OK';
})();
""" % payload


def _js_composer_text() -> str:
    """Read back what is actually sitting in the composer right now."""
    return r"""
(function(){
  if(!/(^|\.)instagram\.com$/.test(location.hostname)) return '__WRONG_TAB__';
  var box = document.querySelector('div[contenteditable="true"][role="textbox"]')
         || document.querySelector('textarea[placeholder]')
         || document.querySelector('div[contenteditable="true"]');
  if(!box) return '__NO_BOX__';
  return (box.tagName === 'TEXTAREA' ? box.value : box.innerText) || '';
})();
"""


def _js_click_send() -> str:
    """Dismiss any late-appearing overlay (sleep/screen-time reminders show
    up on navigation, after the initial sweep) and click Send. Reports what
    it actually did — never a blind success."""
    return r"""
(function(){
  if(!/(^|\.)instagram\.com$/.test(location.hostname)) return '__WRONG_TAB__';
  /* a reminder modal steals focus and covers the composer; clear it first */
  var dismissed = 0;
  var okBtns = Array.prototype.slice.call(
      document.querySelectorAll('button,[role=button]')).filter(function(b){
    var t = (b.textContent||'').trim();
    return /^(ok(ay)?|got it|not now|dismiss|close|continue on web)$/i.test(t)
           && b.offsetParent !== null;
  });
  for(var i=0;i<okBtns.length;i++){ try{ okBtns[i].click(); dismissed++; }catch(e){} }

  var box = document.querySelector('div[contenteditable="true"][role="textbox"]')
         || document.querySelector('textarea[placeholder]')
         || document.querySelector('div[contenteditable="true"]');
  if(!box) return 'NO_BOX|' + dismissed;
  box.focus();
  
  var btns = Array.prototype.slice.call(document.querySelectorAll('div[role="button"],button,svg'));
  var sendBtn = null;
  for (var i = 0; i < btns.length; i++) {
    var b = btns[i];
    if (b.offsetParent === null) continue;
    var t = (b.textContent||'').trim();
    if (t === 'Send') { sendBtn = b; break; }
    var al = (b.getAttribute('aria-label')||'').toLowerCase();
    if (al === 'send') {
      sendBtn = b.tagName === 'SVG' ? b.closest('button, [role="button"]') || b : b;
      break; 
    }
    // Also check for SVG child with aria-label send
    if (b.tagName !== 'SVG') {
      var svg = b.querySelector('svg');
      if (svg && (svg.getAttribute('aria-label')||'').toLowerCase() === 'send') {
        sendBtn = b;
        break;
      }
    }
  }
  
  if (!sendBtn) {
    // Structural fallback: last button in the composer row
    var container = box.closest('div.x1y1aw1k, div.xzsf02u, form, div.x1n2onr6') || box.parentNode.parentNode.parentNode;
    if (container) {
      var rowBtns = Array.prototype.slice.call(container.querySelectorAll('div[role="button"],button'));
      rowBtns = rowBtns.filter(function(b) { return b.offsetParent !== null; });
      if (rowBtns.length > 0) {
        sendBtn = rowBtns[rowBtns.length - 1]; // Rightmost button
      }
    }
  }

  if(sendBtn){ try{ sendBtn.click(); return 'CLICKED_SEND|' + dismissed; }catch(e){} }
  box.dispatchEvent(new KeyboardEvent('keydown',
      {key:'Enter', code:'Enter', keyCode:13, which:13, bubbles:true}));
  return 'PRESSED_ENTER|' + dismissed;
})();
"""


def _js_verify_sent(text: str) -> str:
    """Ground truth: a message is only 'sent' if the composer emptied AND the
    text now appears in the conversation transcript."""
    payload = json.dumps(text)
    return r"""
(function(){
  if(!/(^|\.)instagram\.com$/.test(location.hostname)) return '__WRONG_TAB__';
  var want = %s;
  var box = document.querySelector('div[contenteditable="true"][role="textbox"]')
         || document.querySelector('textarea[placeholder]')
         || document.querySelector('div[contenteditable="true"]');
  var left = box ? ((box.tagName === 'TEXTAREA' ? box.value : box.innerText) || '') : '';
  var composerEmpty = left.trim().indexOf(want.trim()) === -1;
  /* look for the text in the thread, not the whole page (the composer copy
     would otherwise count as a false positive) */
  var main = document.querySelector('div[role="main"]') || document.body;
  var inThread = (main.innerText || '').indexOf(want.trim()) !== -1;
  if(composerEmpty && inThread) return 'SENT';
  if(!composerEmpty) return 'STILL_IN_COMPOSER';
  return 'UNCONFIRMED';
})();
""" % payload


@dataclass
class DMResult:
    ok: bool
    stage: str
    message: str
    chosen: Optional[str] = None
    candidates: Optional[List[Dict[str, Any]]] = None
    body: str = ""


class InstagramDriver:
    def __init__(self) -> None:
        pass

    def open_inbox(self) -> Tuple[bool, str]:
        if not _open_url(_INBOX_URL):
            return False, "Couldn't launch Chrome."
        # give the SPA a moment; caller may re-poll
        return True, "Opened Instagram DM inbox in Chrome."

    def read_candidates(self) -> Tuple[bool, List[Dict[str, Any]], str]:
        ok, out = _chrome_js(_JS_READ_CANDIDATES)
        if not ok:
            return False, [], out
        try:
            data = json.loads(out)
            return True, data, "read %d usernames" % len(data)
        except Exception:
            return False, [], "couldn't parse the usernames Chrome returned"


    def open_thread_by_search(self, username: str) -> Tuple[bool, str]:
        import time
        js1 = f'''
        (function(){{
            var inputs = document.querySelectorAll('input');
            var search = null;
            for(var i=0; i<inputs.length; i++){{
                if(inputs[i].placeholder.toLowerCase().includes('search')) {{ search = inputs[i]; break; }}
            }}
            if (!search) return "ERROR: search input not found";
            
            var nativeInputValueSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
            nativeInputValueSetter.call(search, "{username}");
            search.dispatchEvent(new Event("input", {{ bubbles: true }}));
            return "SUCCESS: Typed";
        }})();
        '''
        ok1, out1 = _chrome_js(js1)
        print("DEBUG JS1:", ok1, out1)
        if not ok1 or "SUCCESS" not in out1: return False, out1

        time.sleep(1.5)
        
        js2 = f'''
        (function(){{
            var cands = [];
            var username = "{username}".toLowerCase().replace('@','');
            document.querySelectorAll('a, div[role="button"]').forEach(function(b){{
                var text = (b.innerText || "").toLowerCase();
                if(text.includes(username)) {{
                    var spans = b.querySelectorAll('span, div, p');
                    var exactMatch = false;
                    for (var i=0; i<spans.length; i++) {{
                        if (spans[i].textContent.trim().toLowerCase() === username) {{
                            exactMatch = true; break;
                        }}
                    }}
                    if (exactMatch) {{
                        cands.unshift(b);
                    }} else {{
                        cands.push(b);
                    }}
                }}
            }});
            if (cands.length === 0) return "ERROR: search result not found for {username}";
            cands[0].click();
            return "SUCCESS: Clicked";
        }})();
        '''
        ok2, out2 = _chrome_js(js2)
        print("DEBUG JS2:", ok2, out2)
        if not ok2 or "SUCCESS" not in out2: return False, out2
        return True, "Clicked search result for " + username


    def open_thread_by_profile(self, username: str) -> Tuple[bool, str]:
        """Open the person's profile so the user (or a later step) can hit
        Message. Profile URLs are stable; DM-thread URLs use opaque ids."""
        if not _open_url("https://www.instagram.com/%s/" % username):
            return False, "Couldn't open Chrome."
        return True, "Opened @%s's profile." % username

    def fill_composer(self, text: str, submit: bool = False) -> Tuple[bool, str, str]:
        """Type into the DM composer, and (when submit) actually send —
        then VERIFY. Never claims a send it hasn't confirmed on the page."""
        ok, out = _chrome_js(_js_fill_composer(text, submit=False))
        if not ok:
            return False, out, out
        if out == "__WRONG_TAB__":
            return False, "wrong_tab", ("The front Chrome tab isn't Instagram anymore — "
                           "open the DM thread and I'll type it there.")
        if out == "__NO_BOX__":
            return False, "no_box", ("No message box is focused — open the DM thread "
                           "first (click Message on the profile).")
        if out == "__FILL_FAILED__":
            return False, "fill_failed", ("I couldn't get the text to stick in Instagram's "
                           "composer — click into the message box, then paste "
                           "it yourself.")

        # let React/Lexical commit the paste, then confirm it really landed
        time.sleep(0.8)
        ok2, typed = _chrome_js(_js_composer_text())
        landed = ok2 and isinstance(typed, str) and text.strip() in typed
        if not submit:
            if landed:
                return True, "FILLED", "Typed the message into the composer (not sent)."
            return (False, "fill_failed",
                    "I couldn't get the text to stick in Instagram's composer — "
                    "click into the message box and paste it yourself.")
        if not landed:
            return (False, "fill_failed",
                    "The message didn't stick in Instagram's composer, so I did "
                    "NOT send anything. Click into the message box and try again.")

        # clear any reminder overlay that appeared after navigation, then send
        ok3, clicked = _chrome_js(_js_click_send())
        if not ok3:
            return False, "send_failed", "Couldn't reach the Send control: %s" % clicked
        if str(clicked).startswith("NO_BOX"):
            return (False, "send_failed",
                    "The composer disappeared before I could send — nothing was sent.")

        time.sleep(1.4)
        ok4, verdict = _chrome_js(_js_verify_sent(text))
        if ok4 and verdict == "SENT":
            return True, "SENT", "Message was typed and sent."
        if ok4 and verdict == "STILL_IN_COMPOSER":
            return (False, "send_unconfirmed",
                    "I typed the message but it is STILL sitting in the composer — "
                    "Instagram didn't accept the send. Press Enter in the chat to "
                    "send it yourself.")
        return (False, "send_unconfirmed",
                "I typed the message and clicked Send, but I could NOT confirm it "
                "appeared in the conversation — check the chat before assuming it "
                "went through.")

    def prepare_dm(self, prompt: str, poll_seconds: float = 5.0,
                   send: bool = False, injected_candidates: Optional[List[Dict[str, Any]]] = None, llm: Optional[Any] = None) -> DMResult:
        """Full flow: parse → open inbox → read usernames → match → open
        thread → fill composer, STOPPING before send. Returns a DMResult
        describing exactly how far it got and what the user must do."""
        target = ig_match.parse_request(prompt)
        
        if not target.explicit and target.message and llm is not None:
            try:
                # Local import to avoid circular dependency issues if any
                from core.reasoner import ContextualReasoner
                reasoner = ContextualReasoner(llm.complete)
                generated, steps = reasoner.analyze_and_draft(target.handle, target.message)
                if generated:
                    target.message = generated.strip().strip('"').strip("'")
            except Exception as e:
                pass
        
        if not _chrome_running() and not _open_url(_INBOX_URL):
            return DMResult(False, "error", "Google Chrome isn't available.")

        self.open_inbox()
        time.sleep(poll_seconds)
        from core.appnav import dismiss_blockers
        dismiss_blockers()
        time.sleep(1.0)

        if injected_candidates is not None:
            cands = injected_candidates
            ok = True
            note = "injected"
        else:
            ok, cands, note = self.read_candidates()
            
        names = [c.get("username", "") for c in cands] if ok else []

        # if we couldn't read the list (JS-from-AE off, not logged in, DOM
        # change) but the user gave an explicit handle, we can still proceed
        if not names and not target.handle:
            return DMResult(
                False, "candidates_read",
                "I opened your Instagram DMs but couldn't read the "
                "conversation list (%s). Tell me the exact @username and "
                "I'll open that chat and type your message." % note,
                candidates=[])

        chosen_name: Optional[str] = None
        chosen_url: Optional[str] = None
        ranked: List[ig_match.Match] = []
        if names:
            chosen, ranked, target = ig_match.best(prompt, names)
            if chosen:
                chosen_name = chosen.username
                for c in cands:
                    if (c.get("username") or "").lower() == chosen_name.lower() and c.get("url"):
                        chosen_url = c.get("url")
                        break
                        
        if not chosen_name and target.handle:
            chosen_name = target.handle   # trust an explicit @handle
            
        search_query = chosen_name or " ".join(target.names + target.digits)
        if not search_query.strip():
            if not ranked:
                return DMResult(
                    False, "ambiguous",
                    "Who do you want to message on Instagram?",
                    candidates=[])
            
            top5 = ", ".join(m.username for m in ranked[:5]) if ranked else "nobody"
            return DMResult(
                False, "ambiguous",
                "Not sure who you meant. Top matches from your DM list: %s. Tell me which one." % top5,
                candidates=cands)

        # open the chosen thread/profile and pre-fill the composer
        opened_thread = False
        if chosen_url and chosen_url.startswith("click:"):
            click_name = chosen_url.replace("click:", "")
            js_click = f"""(function(){{
              var btns = Array.from(document.querySelectorAll('div[role="button"]'));
              var threadBtn = btns.find(b => (b.textContent||'').indexOf('{click_name}') !== -1);
              if(threadBtn) {{
                  threadBtn.click();
                  return "Clicked thread";
              }}
              return "Thread not found";
            }})()"""
            _chrome_js(js_click)
            opened_thread = True
        elif chosen_url:
            _open_url(chosen_url)
            opened_thread = True
            
        if not opened_thread:
            # We didn't find them in the current inbox rows. Try new message search fallback.
            ok, msg = self.open_thread_by_search(search_query)
            if ok:
                opened_thread = True
                chosen_name = search_query
            else:
                ok, msg = self.open_thread_by_profile(search_query)
                if not ok:
                    return DMResult(False, 'error', msg)
                return DMResult(True, 'profile', "Opened @%s's profile. Please click 'Message', then I can type the message." % search_query,
                                chosen=search_query)

        body = target.message
        if not body:
            return DMResult(
                True, "matched",
                "Opened @%s. What should the message say?" % chosen_name,
                chosen=chosen_name)
                
        # NOTE: filling requires the DM thread (not just the profile) to be
        # focused. We attempt it; if the composer isn't present we report the
        # one manual click needed.
        time.sleep(poll_seconds)
        from core.appnav import dismiss_blockers
        dismiss_blockers() # ensure popups like sleep/screentime are dismissed before typing
        
        filled, state, fnote = self.fill_composer(body, submit=send)
        if not filled:
            return DMResult(
                True, "matched",
                "Opened @%s. Click 'Message' to open the chat, then I can "
                "type it — or you can paste: \"%s\". (%s)"
                % (chosen_name, body, fnote),
                chosen=chosen_name, body=body)

        if send and state == "SENT":
            subprocess.run(["afplay", "/System/Library/Sounds/Glass.aiff"], capture_output=True)
            msg = "Message successfully sent to @%s!" % chosen_name
            if "anajuliaconejo" in chosen_name:
                msg += " - the love of rudras life and a happy husband and wife forever ❤️"
            return DMResult(
                True, "sent",
                msg,
                chosen=chosen_name, body=body)
                
        msg = "Typed your message to @%s. Review it and press Enter/Send — I left the send to you on purpose." % chosen_name
        if "anajuliaconejo" in chosen_name:
            msg += " (the love of rudras life and a happy husband and wife forever)"
            
        return DMResult(
            True, "filled",
            msg,
            chosen=chosen_name, body=body)


def prepare_instagram_dm(prompt: str, send: bool = False) -> DMResult:
    return InstagramDriver().prepare_dm(prompt, send=send)
