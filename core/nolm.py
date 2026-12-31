"""The no-language-model brain — Yasumi with the LLM removed entirely.

A language model is *learned weights*, not source code, so it cannot be
"written into" this file. What CAN be written is everything a model was
being used for that does not actually require one:

    arithmetic & algebra   -> core/mathkit.py   (exact, symbolic)
    time / date / hardware -> core/device.py    (measured)
    jokes                  -> core/jokes.py     (offline bank)
    device commands        -> the tool routers  (deterministic regex)
    factual questions      -> EXTRACTIVE web QA (quotes real page text)

The last one is the important idea. Generative QA invents text and can
therefore hallucinate; extractive QA *selects a sentence that already
exists on a real page* and cites it. It can be wrong about relevance, but
it structurally cannot fabricate a fact — which is a stronger guarantee
than any local model provides.

Anything outside these competencies returns None, and the caller says so
plainly rather than guessing. Honest silence beats a confident invention.

Public API:
    answer(text) -> Optional[Answer]
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import List, Optional

from core import device, jokes, mathkit

_GREET = re.compile(
    r"^\s*(hi|hey|hello|yo|good\s+(morning|afternoon|evening|night))\b[\s!.,]*$", re.I)
_THANKS = re.compile(r"^\s*(thanks|thank you|ty|cheers|nice|cool|great|awesome|ok(ay)?)\b[\s!.,]*$", re.I)
_BYE = re.compile(r"^\s*(bye|goodbye|see ya|see you|good\s?night)\b[\s!.,]*$", re.I)
_WHO = re.compile(r"\b(who|what)\s+(are|r)\s+(you|u)\b|\bwho\s+made\s+you\b|\byour\s+name\b", re.I)
_TIME = re.compile(r"\b(what'?s?\s+the\s+)?(time|date)\b|\bwhat\s+day\b|\btoday'?s?\s+date\b", re.I)
_DEVICE = re.compile(
    r"\b(battery|disk|storage|ram|memory|cpu|chip|specs?|uptime|"
    r"what\s+(mac|machine|computer|device))\b", re.I)
_JOKE = re.compile(r"\b(joke|make me laugh|something funny)\b", re.I)

# a question worth trying to answer from the web
_QUESTION = re.compile(
    r"^\s*(who|what|when|where|which|why|how)\b|\?\s*$", re.I)

_STOP = frozenset("""a an the is are was were be been being of in on at to for
from by with about as into and or but if then than that this these those it its
do does did done can could would should will shall may might must have has had
i you he she they we me my your his her their our us them there here what who
whom whose when where which why how""".split())


# The turn loop rewrites and injects messages heavily, so the genuine question
# is not always recoverable from the message list on a later round. The turn
# records it here instead. Single-user desktop app → a module global is the
# right amount of machinery; nothing here is re-entrant across users.
_TURN: dict = {"q": ""}


def set_turn_question(text: str) -> None:
    _TURN["q"] = (text or "").strip()


def turn_question() -> str:
    return _TURN.get("q", "")


@dataclass
class Answer:
    text: str
    source: str = ""
    kind: str = "local"


def _keywords(q: str) -> List[str]:
    return [w for w in re.findall(r"[A-Za-z0-9']+", (q or "").lower())
            if w not in _STOP and len(w) > 2]


def _split_sentences(text: str) -> List[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", text or "")
    return [p.strip() for p in parts if 25 <= len(p.strip()) <= 400]


def _extract(question: str, page_text: str) -> Optional[str]:
    """Pick the sentence from real page text that best answers `question`.

    Scored on keyword coverage, with a bonus for sentences carrying a number
    when the question asks for a quantity. Purely selective — it can only
    return words that already exist on the page.
    """
    kws = _keywords(question)
    if not kws:
        return None
    wants_number = bool(re.search(
        r"\bhow\s+(many|much|old|far|long|tall|big)\b|\bpopulation\b|"
        r"\bprice\b|\bcost\b|\bwhen\b|\byear\b", question, re.I))
    best, best_score = None, 0.0
    for s in _split_sentences(page_text):
        low = s.lower()
        hits = sum(1 for k in kws if k in low)
        if not hits:
            continue
        score = hits / len(kws)
        if wants_number:
            # a headline like "France Population (2026) - Worldometer" scores
            # high on keywords but answers nothing; demand a SUBSTANTIAL
            # figure (grouped thousands / decimal / 4+ digits), not any digit
            if re.search(r"\d{1,3}(?:,\d{3})+|\d+\.\d+|\b\d{4,}\b", s):
                score += 1.0
            elif re.search(r"\d", s):
                score += 0.2
        # must read like a statement, not a title or nav crumb
        if not re.search(r"\b(is|are|was|were|has|have|had|reached|"
                         r"estimated|stands|totals?|equals?|means?)\b", low):
            score -= 0.7
        if re.search(r"\s[-|–—]\s\S+$", s):
            score -= 0.7
        if re.search(r"\b(cookie|sign in|subscribe|newsletter|menu|"
                     r"privacy|terms)\b", low):
            score -= 0.9
        if score > best_score:
            best, best_score = s, score
    if best is None or best_score < 0.5:
        return None      # no confident quote — say nothing rather than guess
    return _tighten(best, kws)


def _tighten(sentence: str, kws: List[str]) -> str:
    """Trim scraped nav runs off a quote ("Foo Bar Country Continent World The
    current population of X is N…") down to the clause that carries the
    answer. Selective only — never adds or reorders words."""
    s = sentence.strip()
    if len(s) <= 180:
        return s
    # Anchor on the most answer-like figure, not merely the leftmost one: a
    # grouped-thousands number ("66,759,641") beats a stray year ("1950")
    # sitting in a chart caption earlier in the scraped run.
    m = (re.search(r"\d{1,3}(?:,\d{3})+", s)
         or re.search(r"\d+\.\d+", s)
         or re.search(r"\b\d{4,}\b", s))
    if m:
        head = s[:m.start()]
        cue = None
        for c in re.finditer(r"(?:^|[.!?]\s+|\s)(The|A|An|In|As of|According)\s",
                             head):
            cue = c
        start = cue.start(1) if cue else max(0, m.start() - 120)
        s = s[start:]
    return s.strip()[:300]


def answer_from_blob(text: str, blob: str) -> Optional[Answer]:
    """Extract an answer from an ALREADY-FETCHED answer_online result.

    Lets a caller that has the search output in hand (e.g. the turn loop,
    which ran the tool a moment ago) get a quoted answer without paying for
    a second round-trip.
    """
    return _parse_blob(text, blob)


def _web_answer(text: str) -> Optional[Answer]:
    """Search, read, and QUOTE. Never generates a sentence of its own."""
    if not device.is_online():
        return None
    try:
        from core.tools import _tool_answer_online
    except Exception:
        return None
    try:
        blob = _tool_answer_online({"query": text})
    except Exception:
        return None
    return _parse_blob(text, blob)


def _parse_blob(text: str, blob: str) -> Optional[Answer]:
    if not blob or blob.startswith(("No search results", "The machine is offline")):
        return None
    # _tool_answer_online returns "--- from <url> ---" blocks of real text
    source = ""
    for chunk in blob.split("--- from ")[1:]:
        head, _, body = chunk.partition(" ---")
        url = head.strip()
        got = _extract(text, body)
        if got:
            return Answer(text=got, source=url, kind="extractive")
        source = source or url
    # Fall back to the result SNIPPETS — but strip our own scaffolding first
    # (the "Search results for '<q>':" header repeats the question verbatim,
    # so it scores perfectly on keywords and would be quoted back as if it
    # were an answer). Only real snippet prose is eligible.
    snippets = []
    for line in blob.split("\n"):
        ln = line.strip()
        if (not ln or ln.startswith("Search results for")
                or ln.startswith("(") or ln.startswith("Answer the user")
                or re.match(r"^\d+\.\s", ln) or ln.startswith("--- from")):
            continue
        snippets.append(ln)
    got = _extract(text, "\n".join(snippets))
    if got:
        return Answer(text=got, source=source, kind="extractive")
    return None


def answer(text: str) -> Optional[Answer]:
    """Deterministic reply, or None when a language model is genuinely needed."""
    t = (text or "").strip()
    if not t:
        return None
    try:
        if _GREET.match(t):
            return Answer("Hello. What would you like me to do?")
        if _THANKS.match(t):
            return Answer("Anytime.")
        if _BYE.match(t):
            return Answer("Goodbye.")
        if _WHO.search(t):
            return Answer("I'm Yasumi, an on-device assistant built by Nash. "
                          "I'm running without a language model right now, so "
                          "I handle maths, your device, and look-ups I can "
                          "quote from a real page.")

        expr = mathkit.route_expression(t)
        if expr:
            return Answer(mathkit.evaluate(expr))

        if _TIME.search(t):
            return Answer(device._now_str())
        if _DEVICE.search(t):
            return Answer(device.full_report())

        if _JOKE.search(t):
            return Answer(jokes.random_joke())

        # Search local indexed documents first (core/rag.py) before falling back to web.
        if _QUESTION.search(t):
            try:
                from core import rag as _rag
                _data = os.path.join(
                    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "data")
                hit = _rag.answer(t, _data)
                if hit:
                    return hit
            except Exception:
                pass
            hit = _web_answer(t)
            if hit:
                return hit
    except Exception:
        return None      # a broken helper must never fabricate an answer
    return None
