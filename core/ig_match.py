"""Instagram target matcher — decide WHO to DM from a messy prompt.

The user rarely gives a clean @handle. They say "text the guy whose username
has 200820 in it", "dm rudra.200820 saying hi", "message john with the
underscores", or "the account that's my name plus my birth year". This module
turns that into a ranked guess against the usernames actually present in the
user's followers list / DM threads.

Two stages, both pure and offline-testable:

1. parse_request(prompt) → Target
   Pulls apart the sentence into: an explicit @handle (if any), free name
   words, digit runs (200820), special-character shape hints (dots vs
   underscores), and — separately — the MESSAGE the user wants to send.

2. rank(target, candidates) → [(username, score, reasons)]
   Scores each candidate username from the browsed list against the target
   signals, with a fuzzy fallback so "jon" still finds "john_doe". No network,
   no Instagram — feed it whatever usernames the driver scraped.

Nothing here sends anything; it only decides who the user most likely meant.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple


# words that introduce the message BODY (after the target is named). These
# are body-introducers only — the leading command verb ("message/dm/text")
# is NOT here, or it would split at position 0 and swallow the whole target.
_BODY_MARKER = re.compile(
    r"\b(?:saying|that says?|which says?|with the (?:message|text)|"
    r"the message|tell (?:him|her|them|'?em)|to say)\b\s*[:\-]?\s*", re.I)
# a leading command verb to strip off the front of the target part
_LEAD_VERB = re.compile(
    r"^\s*(?:please\s+|can you\s+|could you\s+|hey[, ]+)*"
    r"(?:message|msg|dm|text|send|write|shoot|ping)\b\s*(?:a\s+)?", re.I)
# "… to <target>" trailing form ("send hi to john")
_TO_TAIL = re.compile(r"\bto\s+@?([A-Za-z0-9._]{2,30})\s*$", re.I)
# an explicit handle: @foo.bar_123  (IG allows letters, digits, '.', '_')
_HANDLE = re.compile(r"@([A-Za-z0-9._]{1,30})")
# a handle-shaped bare token (internal '.' or '_'), e.g. n_a_s_h, rudra.200820
# The tail is OPTIONAL so a handle ending in a separator — "anajuliaconejo_",
# an extremely common Instagram style — is recognised too. Requiring a tail
# meant those fell through and the recipient came back as None.
_PSEUDO_HANDLE = re.compile(r"\b([A-Za-z0-9]{2,}[._][A-Za-z0-9._]*)")
# a quoted message body. MATCHED pairs only, so ordinary contractions
# ("I'll", "don't") are NOT read as a quote — a straight ' only opens a
# quote when it is not flanked by letters. Groups: double / “smart” /
# ‘smart single’ / 'straight single'.
_QUOTED = re.compile(
    r'"([^"]{1,500})"'
    r"|“([^”]{1,500})”"
    r"|‘([^’]{1,500})’"
    r"|(?<![A-Za-z])'([^']{1,500})'(?![A-Za-z])")
# command-noun echoes that are NOT a real message body — "send a MESSAGE to
# X" must ask what to say, not DM the literal word "message"
_FILLER_BODY = frozenset({"message", "msg", "text", "note", "dm", "a message",
                          "a msg", "something", "a message to"})
# platform / filler words that are never a person's name
_STOP = frozenset("""
a an the to on in my me i you your for and or of is it that this with please
pls send message msg text texting dm dming saying say tell him her them account
profile user username handle person guy girl friend follower followers following
instagram insta ig direct inbox whose has have with named called about who one
the1 need want should could would can hey hi hello yo sup someone somebody
""".split())


@dataclass
class Target:
    handle: Optional[str] = None          # explicit @handle if present
    names: List[str] = field(default_factory=list)
    digits: List[str] = field(default_factory=list)
    wants_dot: bool = False
    wants_underscore: bool = False
    message: str = ""
    explicit: bool = False

    def is_empty(self) -> bool:
        return not (self.handle or self.names or self.digits)


def _split_message(prompt: str) -> Tuple[str, str, bool]:
    """Return (target_part, message_part, explicit). `explicit` is True when
    a body marker/quote/handle-anchored body clearly delimited the message
    (so we trust it), False when we only guessed."""
    m = _BODY_MARKER.search(prompt)
    if m:
        return prompt[:m.start()].strip(), prompt[m.end():].strip(), True

    q = _QUOTED.search(prompt)
    if q:
        body = next((g for g in q.groups() if g is not None), "").strip()
        target_part = (prompt[:q.start()] + " " + prompt[q.end():]).strip()
        return target_part, body, True

    # Ignore digit-flanked colons (e.g. 3:30, 16:9) so times/ratios stay in the body.
    cm = re.search(r"(?<!\d):(?!\d)\s*", prompt)
    if cm and prompt[cm.end():].strip():
        return prompt[:cm.start()].strip(), prompt[cm.end():].strip(), True

    body = _LEAD_VERB.sub("", prompt).strip()
    body = re.sub(r"\s+on\s+(?:instagram|insta|ig)\s*$", "", body, flags=re.I)

    # Handle "send <msg> to <target>" unless pre-'to' is descriptive target text or filler.
    to_tail = _TO_TAIL.search(body)
    if to_tail and not _HANDLE.search(body):
        msg_part = body[:to_tail.start()].strip()
        tgt = to_tail.group(1)
        if (msg_part and msg_part.lower() not in _FILLER_BODY
                and not re.search(
                    r"\b(?:whose|the (?:one|guy|girl|account|person)|with|"
                    r"that)\b", msg_part, re.I)):
            return tgt, msg_part, True

    h = _HANDLE.search(body) or _PSEUDO_HANDLE.search(body)
    if h:
        target_part = body[:h.end()].strip()
        message = body[h.end():].strip()
        return target_part, message, bool(message)

    # Split "<identifier> <message>" when the first token looks like a handle.
    toks = body.split()
    if len(toks) >= 2:
        first = toks[0].strip(".,!?").lower()
        looks_id = (first not in _STOP and len(first) >= 4
                    and (any(ch.isdigit() for ch in first)
                         or re.fullmatch(r"[a-z0-9]+", first) is not None))
        rest = " ".join(toks[1:]).strip()
        # don't split if the "rest" is itself descriptive target language
        rest_is_target = bool(re.match(
            r"(?:whose|who|with|that|the|from|in)\b", rest, re.I))
        if looks_id and rest and not rest_is_target:
            return first, rest, False

    return body, "", False


def parse_request(prompt: str) -> Target:
    prompt = (prompt or "").strip()
    
    t = Target()
    
    gc_match = re.search(r'(?:(?:the\s+)?(?:gc|group(?:\s+chat)?)\s+)?\"([^\"]+)\"\s+(.*)', prompt, re.I)
    if gc_match and "@" not in prompt:
        t.message = gc_match.group(2).strip()
        t.message = re.sub(r"\s+on\s+(?:instagram|insta|ig)\s*$", "", t.message, flags=re.I)
        t.explicit = True
        t.handle = gc_match.group(1).strip()
        return t

    if "@" not in prompt and not re.search(r'\"([^\"]+)\"', prompt):
        return t

    target_part, message, _explicit = _split_message(prompt)
    t.message = message
    t.explicit = _explicit

    h = _HANDLE.search(target_part)
    if h:
        t.handle = h.group(1).strip(".").lower()
    else:
        ph = _PSEUDO_HANDLE.search(target_part)
        if ph:
            t.handle = ph.group(1).strip(".").lower()
            
    if not t.handle and "@" in prompt:
        h_any = _HANDLE.search(prompt) or _PSEUDO_HANDLE.search(prompt)
        if h_any:
            t.handle = h_any.group(1).strip(".").lower()

    low = target_part.lower()
    t.wants_dot = bool(re.search(r"\bdots?\b|\bperiods?\b", low))
    t.wants_underscore = bool(re.search(r"\bunderscores?\b", low))
    t.digits = re.findall(r"\d{2,}", target_part)

    for raw in re.findall(r"[A-Za-z][A-Za-z0-9._]*", target_part):
        w = raw.strip("._").lower()
        if len(w) < 2 or w in _STOP:
            continue
        t.names.append(w)

    if t.handle:
        for piece in re.split(r"[._]", t.handle):
            piece = re.sub(r"[^a-z0-9]", "", piece.lower())
            if len(piece) >= 2 and not piece.isdigit() and piece not in t.names:
                t.names.append(piece)

    return t


def _norm(u: str) -> str:
    return (u or "").lstrip("@").strip().lower()


def score(candidate: str, target: Target) -> Tuple[float, List[str]]:
    """Score one candidate username against the parsed target. Higher = more
    likely the intended person. Returns (score, human-readable reasons)."""
    c = _norm(candidate)
    if not c:
        return 0.0, []
    reasons: List[str] = []
    s = 0.0

    if target.handle:
        th = target.handle
        if c == th:
            return 100.0, ["exact handle @%s" % th]
        if th in c or c in th:
            s += 40.0
            reasons.append("handle substring @%s" % th)
        else:
            ratio = difflib.SequenceMatcher(None, c, th).ratio()
            if ratio >= 0.8:
                s += 30.0 * ratio
                reasons.append("handle ~%.0f%%" % (ratio * 100))

    digit_core = re.sub(r"[^0-9]", "", c)
    for d in target.digits:
        if d in c:
            s += 35.0
            reasons.append("contains %s" % d)
        elif d in digit_core:
            s += 25.0
            reasons.append("digits %s" % d)

    alpha_core = re.sub(r"[^a-z]", "", c)
    for name in target.names:
        na = re.sub(r"[^a-z]", "", name)
        if not na:
            continue
        if na and na in c:
            s += 20.0
            reasons.append("has '%s'" % name)
        elif na and na in alpha_core:
            s += 14.0
            reasons.append("~has '%s'" % name)
        else:
            ratio = difflib.SequenceMatcher(None, alpha_core, na).ratio()
            if ratio >= 0.72:
                s += 12.0 * ratio
                reasons.append("fuzzy '%s' %.0f%%" % (name, ratio * 100))

    if target.wants_dot and "." in c:
        s += 9.0
        reasons.append("has dot")
    if target.wants_underscore and "_" in c:
        s += 9.0
        reasons.append("has underscore")

    return s, reasons


@dataclass
class Match:
    username: str
    score: float
    reasons: List[str]


def rank(target: Target, candidates: List[str]) -> List[Match]:
    """Rank candidate usernames best-first. Ties keep input order (stable)."""
    scored: List[Match] = []
    for cand in candidates:
        sc, why = score(cand, target)
        if sc > 0:
            scored.append(Match(_norm(cand), sc, why))
    scored.sort(key=lambda m: m.score, reverse=True)
    return scored


def best(prompt: str, candidates: List[str],
         accept: float = 18.0, margin: float = 8.0
         ) -> Tuple[Optional[Match], List[Match], Target]:
    """Convenience: parse + rank + decide.

    Returns (chosen, ranked, target). `chosen` is set only when the top
    match clears `accept` AND beats the runner-up by `margin` — otherwise
    it's None and the caller should show `ranked` for the user to pick,
    never guessing a recipient (same rule as Contacts resolution)."""
    target = parse_request(prompt)
    ranked = rank(target, candidates)
    if not ranked:
        return None, [], target
    top = ranked[0]
    runner = ranked[1].score if len(ranked) > 1 else 0.0
    if top.score >= accept and (top.score - runner) >= margin:
        return top, ranked, target
    # an unambiguous exact handle always wins even without a margin
    if top.score >= 100.0:
        return top, ranked, target
    return None, ranked, target
