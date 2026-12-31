"""Dynamic output sizing — scale the reply to what the prompt actually needs.

`power.py` caps tokens per POWER MODE, so "what is 2+2" and "write a detailed
comparison" share one budget: short answers are free to ramble and long ones
get truncated mid-thought. This module sizes each reply from the prompt
itself.

Pure regex over the user's text — no model call, no I/O, microseconds — so
it costs nothing on the hot path. Returns a hard token cap AND a one-line
style directive, because a cap alone produces truncation rather than
brevity: the model must be TOLD to be short, then bounded as a backstop.

Public API:
    budget(text, ceiling=None) -> Budget(tokens, style, tier)
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# explicit user instructions win over every inference below
_ASK_TINY = re.compile(
    r"\b(one|1|single)\s+(word|line|sentence)\b|\bjust\s+the\s+(answer|number|"
    r"name)\b|\byes\s+or\s+no\b|\bin\s+brief\b|\bbriefly\b|\bshort(ly)?\b|"
    r"\btl;?dr\b|\bsummar(y|ise|ize)\s+in\s+a\s+(line|sentence)\b", re.I)
_ASK_LONG = re.compile(
    r"\bin\s+(detail|depth)\b|\bdetailed\b|\bthorough(ly)?\b|\bcomprehensive\b|"
    r"\bexhaustive\b|\bstep[-\s]?by[-\s]?step\b|\bexplain\s+(fully|everything|"
    r"in\s+depth)\b|\bdeep\s+dive\b|\bessay\b|\bwrite\s+(me\s+)?an?\s+"
    r"(article|report|guide|tutorial)\b|\bat\s+length\b|\blong\s+form\b", re.I)

# shape of the request when the user gave no explicit length
_TINY = re.compile(
    r"^\s*(hi|hey|hello|yo|thanks|thank you|ok|okay|cool|nice|got it|sure|"
    r"yes|no|yep|nope|bye|good (morning|night|evening))\b[\s!.?]*$", re.I)
_LOOKUP = re.compile(
    r"^\s*(what|who|when|where|which)\s+(is|are|was|were|does|did|s)\b|"
    r"^\s*how\s+(much|many|old|far|long)\b|\bconvert\b|\bcalculate\b|"
    r"\bwhat'?s\b", re.I)
_COMMAND = re.compile(
    r"^\s*(open|close|quit|play|pause|set|turn|mute|unmute|send|message|"
    r"email|dm|text|screenshot|run|launch|start|stop|delete|move|copy|"
    r"rename|install|download)\b", re.I)
_EXPLAIN = re.compile(
    r"\b(explain|why|how does|how do|how to|compare|difference between|"
    r"pros and cons|walk me through|teach me|analyse|analyze|review|"
    r"evaluate|design|architect|plan)\b", re.I)
_BUILD = re.compile(
    r"\b(write|build|create|make|generate|implement|code|script|program|"
    r"refactor|draft)\b", re.I)

_STYLE = {
    "tiny":   "Answer in one short sentence. No preamble, no restating the question.",
    "short":  "Answer directly in 1-3 sentences. State the result first; no filler.",
    "medium": "Answer in a tight paragraph or a short list. Cover it, then stop.",
    "long":   "Give a complete, well-structured answer with the depth the "
              "question deserves. No padding, no repetition.",
    "full":   "Produce the complete artifact in full. Never truncate, never "
              "use placeholders or '...' — write every part.",
}
_TOKENS = {"tiny": 96, "short": 256, "medium": 640, "long": 1536, "full": -1}
_ORDER = ["tiny", "short", "medium", "long", "full"]


@dataclass(frozen=True)
class Budget:
    tokens: int
    style: str
    tier: str


def _tier(text: str) -> str:
    t = (text or "").strip()
    if not t:
        return "short"
    if _ASK_TINY.search(t):
        return "tiny"
    if _ASK_LONG.search(t):
        return "long"
    if _BUILD.search(t) and re.search(
            r"\b(code|script|program|function|class|file|html|css|python|"
            r"javascript|game|app|page|document|essay|report|letter)\b", t, re.I):
        return "full"
    if _TINY.match(t):
        return "tiny"
    if _COMMAND.match(t):
        return "tiny"          # a device action needs a one-line confirmation
    if _EXPLAIN.search(t):
        return "long" if len(t) > 120 else "medium"
    if _LOOKUP.search(t):
        return "short"
    return "medium" if len(t) > 160 else "short"


def budget(text: str, ceiling: int | None = None) -> Budget:
    """Size the reply for this prompt.

    `ceiling` is the active power-mode cap: sizing may go BELOW it (that is
    the whole point) but never above, so a low-power mode stays honoured.
    """
    tier = _tier(text)
    tokens = _TOKENS[tier]
    if ceiling is not None and ceiling > 0:
        # -1 (uncapped) must still be clamped by an explicit ceiling
        tokens = ceiling if tokens < 0 else min(tokens, ceiling)
    return Budget(tokens=tokens, style=_STYLE[tier], tier=tier)
