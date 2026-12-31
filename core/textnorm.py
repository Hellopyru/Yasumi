"""Typo tolerance for Yasumi's deterministic routers.

The LLM itself already reads past typos fine (it's a language model). The
brittle part is the FAST, zero-latency deterministic routers in
core/yasumi.py — regexes and keyword lookups for media commands, math
expressions, and origin questions — which fail outright on a misspelled
trigger word ("spofify", "documnet", "who maed you") and silently fall
through to a slower full LLM turn.

correct_for_routing() nudges misspelled DOMAIN keywords (app names, verbs,
nouns the routers key off) toward their canonical spelling using bounded
edit distance, and leaves everything else — ordinary words, names, slang
— completely untouched. It is used ONLY to give the deterministic routers
a second look; the original text is always what's stored in history and
sent to the LLM. Never raises.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

# Canonical spellings the deterministic routers key off. Keep this list
# tight — every entry is a word a typo could plausibly disqualify a fast
# path over, not a general vocabulary. Deliberately excludes "letter":
# common words ("better", "latter", "litter", "bitter", "batter") land
# within edit distance 1-2 of it with no tie, so it silently rewrote
# ordinary sentences and false-armed the _DOC_ASK guard in yasumi.py.
# _DOC_ASK still matches "letter" literally; it just loses typo-tolerance
# for that one word, which is the safe trade.
_KEYWORDS = [
    "open", "close", "quit", "play", "pause", "resume", "stop", "next",
    "previous", "volume", "mute", "unmute", "screenshot", "folder", "file",
    "path", "document", "docx", "essay", "report", "note",
    "search", "google", "browse", "website", "weather", "spotify",
    "youtube", "music", "calculate", "calc", "compute", "evaluate", "solve",
    "remember", "forget", "memory", "time", "date", "joke", "jokes",
    "funny", "laugh", "hilarious", "kidding", "creator", "developer",
    "designer", "maker", "invented", "programmed", "trained", "coded",
    "built", "created", "made", "team", "nash", "rudra", "vision",
]

# Never "correct" these into a keyword even if edit distance is small —
# common short words that collide with keyword spellings by chance.
_STOPWORDS = {
    "the", "and", "is", "are", "was", "were", "to", "of", "in", "on", "at",
    "it", "my", "me", "you", "your", "for", "a", "an", "do", "does", "did",
    "can", "could", "will", "would", "i", "im", "please", "not", "no",
    "yes", "ok", "so", "if", "be", "as", "by", "or", "we", "he", "she",
    "they", "this", "that", "with", "from", "have", "has", "had", "want",
    "need", "like", "just", "now", "then", "than", "what", "who", "how",
    "when", "where", "why", "which",
}

_WORD_RE = re.compile(r"[A-Za-z]+")


def _threshold(length: int) -> int:
    if length <= 4:
        return 1
    if length <= 7:
        return 2
    return 3


def _edit_distance(a: str, b: str, cap: int) -> int:
    """Bounded optimal-string-alignment distance (Levenshtein + adjacent
    transposition as a single edit, so "maed" ~ "made" costs 1, not 2).
    Returns cap+1 once exceeded — routing only cares whether distance is
    within a small threshold, not the exact value for far-apart strings."""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > cap:
        return cap + 1
    prev2: List[int] = []
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        best = cur[0]
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            val = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if (i > 1 and j > 1 and a[i - 1] == b[j - 2]
                    and a[i - 2] == b[j - 1]):
                val = min(val, prev2[j - 2] + 1)
            cur[j] = val
            best = min(best, val)
        if best > cap:
            return cap + 1
        prev2 = prev
        prev = cur
    return prev[lb]


def _nearest_keyword(token: str) -> Optional[str]:
    low = token.lower()
    if low in _KEYWORDS or low in _STOPWORDS or len(low) < 3:
        return None
    cap = _threshold(len(low))
    best_word: Optional[str] = None
    best_dist = cap + 1
    second_dist = cap + 1
    for kw in _KEYWORDS:
        if abs(len(kw) - len(low)) > cap:
            continue
        d = _edit_distance(low, kw, cap)
        if d < best_dist:
            second_dist = best_dist
            best_dist = d
            best_word = kw
        elif d < second_dist:
            second_dist = d
    if best_word is None or best_dist > cap:
        return None
    if best_dist == second_dist:   # ambiguous — two equally-close keywords
        return None
    return best_word


_CACHE: Dict[str, str] = {}
_CACHE_MAX = 512


def correct_for_routing(text: str) -> str:
    """Best-effort typo correction for routing only. Never raises.

    Only touches tokens that are NOT already a known keyword/stopword and
    land within a small edit-distance of exactly one keyword — ordinary
    words, names and slang pass through completely unchanged.
    """
    try:
        text = str(text or "")
        if not text or not _WORD_RE.search(text):
            return text
        cached = _CACHE.get(text)
        if cached is not None:
            return cached

        changed = False

        def sub(m: "re.Match[str]") -> str:
            nonlocal changed
            token = m.group(0)
            repl = _nearest_keyword(token)
            if repl is None:
                return token
            changed = True
            # preserve the token's original casing style
            if token.isupper():
                return repl.upper()
            if token[0].isupper():
                return repl.capitalize()
            return repl

        result = _WORD_RE.sub(sub, text)
        out = result if changed else text
        if len(_CACHE) < _CACHE_MAX:
            _CACHE[text] = out
        return out
    except Exception:
        return text
