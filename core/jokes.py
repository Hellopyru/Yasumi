"""Yasumi's sense of humor — a curated offline joke bank.

Fully on-device: no internet, no LLM round-trip required. Backs the
`tell_joke` tool and the deterministic joke router in core/yasumi.py, so
"tell me a joke" gets an instant, funny, zero-latency reply even offline,
while the model is still free to riff on top of it or make up its own
in ordinary conversation (see the Humor section of IDENTITY).

Public API (never raises):
    random_joke(category=None) -> str
    categories() -> list[str]
"""

from __future__ import annotations

import hashlib
import re
import time
from typing import Any, Dict, List, Optional, Tuple

_JOKES: Dict[str, List[str]] = {
    "puns": [
        "I told my computer I needed a break, and it said no problem — it "
        "gave me a byte.",
        "Parallel lines have so much in common. It's a shame they'll never "
        "meet.",
        "I used to be a banker, but I lost interest.",
        "A bicycle can't stand on its own because it's two-tired.",
        "I'm reading a book on anti-gravity. It's impossible to put down.",
        "I only know 25 letters of the alphabet. I don't know y.",
        "The rotation of the Earth really makes my day.",
        "I used to hate facial hair, but then it grew on me.",
        "Time flies like an arrow. Fruit flies like a banana.",
        "I'd tell you a chemistry joke, but I know I wouldn't get a reaction.",
    ],
    "tech": [
        "Why do programmers prefer dark mode? Because light attracts bugs.",
        "There are 10 kinds of people: those who understand binary, and "
        "those who don't.",
        "A SQL query walks into a bar, walks up to two tables, and asks: "
        "'Can I join you?'",
        "Why do Java developers wear glasses? Because they don't C#.",
        "How many programmers does it take to change a light bulb? None — "
        "that's a hardware problem.",
        "I would tell you a UDP joke, but you might not get it.",
        "A byte walks into a bar looking miserable. The bartender asks "
        "what's wrong. 'Parity error,' it says. 'You look the same to "
        "me,' says the bartender.",
        "My code doesn't work, I have no idea why. My code works, I have "
        "no idea why.",
        "Why was the computer cold? It left its Windows open.",
        "There's no place like 127.0.0.1.",
    ],
    "dad": [
        "I'm afraid for the calendar. Its days are numbered.",
        "What do you call a fish with no eyes? A fsh.",
        "I used to play piano by ear, but now I use my hands.",
        "Why don't skeletons fight each other? They don't have the guts.",
        "I ordered a chicken and an egg online. I'll let you know.",
        "What do you call a factory that makes decent products? A "
        "satisfactory.",
        "I'm on a seafood diet. I see food, and I eat it.",
        "Why did the scarecrow win an award? He was outstanding in his "
        "field.",
        "I stayed up all night wondering where the sun went, then it "
        "dawned on me.",
        "Did you hear about the guy who invented Lifesavers? They say he "
        "made a mint.",
    ],
    "oneliners": [
        "I'm not lazy, I'm on energy-saving mode.",
        "My bed is a magical place where I suddenly remember everything I "
        "forgot to do.",
        "I'm on a whiskey diet. I've lost three days already.",
        "Common sense is like deodorant — the people who need it most "
        "never use it.",
        "I told my therapist about my inner peace. She said it was worth a "
        "shot.",
        "Behind every great person is a substantial amount of coffee.",
        "I put my phone in airplane mode, but it's still not flying.",
        "Light travels faster than sound, which is why some people appear "
        "bright until they speak.",
        "I'm not arguing, I'm just explaining why I'm right.",
        "Procrastinate now, don't put it off.",
    ],
}

_ALL: List[str] = [j for group in _JOKES.values() for j in group]


def categories() -> List[str]:
    return sorted(_JOKES.keys())


def random_joke(category: Optional[str] = None) -> str:
    """A joke from the bank. Never raises; unknown category -> any joke.

    Picks deterministically off the current time so repeats are rare in
    a session without needing real randomness (the codebase avoids
    Math.random()-equivalents in a few places for reproducibility, and a
    hash-of-time index is plenty here — nobody needs cryptographic
    randomness to hear a dad joke).
    """
    try:
        pool = _JOKES.get(str(category or "").strip().lower()) or _ALL
        if not pool:
            return "I've got nothing — my joke book is empty. That's the joke."
        seed = "%s|%d" % (category or "", time.time_ns())
        idx = int(hashlib.sha256(seed.encode()).hexdigest(), 16) % len(pool)
        return pool[idx]
    except Exception:
        return _ALL[0] if _ALL else "Why did the joke fail to load? Ask Nash."


# core/mathkit.py: a crystal-clear joke request is answered instantly
# from the offline bank instead of gambling on the model's own timing.
_JOKE_ASK = re.compile(
    # "tell"/"share" must sit directly next to a determiner ("a"/"some"/
    # "any"), with at most one descriptive word for category hints like
    # "tell me a tech joke" — not just co-occur anywhere in the clause,
    # so reflective mentions ("I have to say, jokes about my boss...")
    # don't false-positive.
    r"\btell\s+(?:me\s+|us\s+)?(?:a|an|some|any)\s+(?:\w+\s+)?(?:jokes?|puns?)\b"
    r"|\bshare\s+(?:a\s+|some\s+)?(?:jokes?|puns?)\b"
    # "got/know/have" needs "any" right after it — "know any jokes" is a
    # request; "I know some jokes are inappropriate" is not.
    r"|\b(?:got|know|have)\s+any\b[^.?!]{0,20}\b(?:jokes?|puns?)\b"
    r"|\bmake\s+(?:a\s+)?(?:joke|pun)\b"
    r"|\bcrack\s+(?:a\s+)?(?:joke|pun)\b"
    r"|\bmake\s+me\s+laugh\b"
    r"|\bsay\s+something\s+funny\b"
    r"|\bbe\s+funny\b",
    re.I)

_CATEGORY_HINTS = [
    (re.compile(r"\b(?:tech|programmer|coding|computer|developer)\b", re.I), "tech"),
    (re.compile(r"\bdad\b", re.I), "dad"),
    (re.compile(r"\bpuns?\b", re.I), "puns"),
    (re.compile(r"\bone[- ]?liners?\b", re.I), "oneliners"),
]


def route_intent(user_text: str) -> Optional[Tuple[str, Dict[str, Any]]]:
    """(tool_name, args) for an unambiguous joke request, else None."""
    text = str(user_text or "").strip()
    if not text or not _JOKE_ASK.search(text):
        return None
    for pattern, category in _CATEGORY_HINTS:
        if pattern.search(text):
            return ("tell_joke", {"category": category})
    return ("tell_joke", {})
