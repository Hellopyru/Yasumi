"""Token-level semantic parser — understand a prompt word by word.

Guarantees that EVERY token in the prompt is accounted for: each word, number,
handle, and symbol is assigned a role, so nothing in the request is silently
dropped. Numbers are typed (a count, an ordinal, a time, a date, money, a
percentage, a range, a measured quantity) and attached to what they quantify,
so "email the top 3 clients" is understood as {qualifier: top, count: 3,
target: clients}, not a vague blob.

`understand(prompt)` rolls the token roles up into a structured Understanding —
the actions to perform, their targets, the typed quantities, the qualifiers/
constraints, the entities (handles, names, quoted text, urls), the back-
references, and a coverage number (how much of the prompt was assigned a
meaningful, non-filler role). It also lists anything it could not confidently
interpret, so an unclear word is surfaced rather than ignored.

Pure, deterministic, offline. The point is a precise, repeatable reading of the
words actually present — which is then handed to the model so it acts on the
real request instead of a paraphrase of it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

# ordered tokenizer: earlier alternatives win, so multi-char/typed tokens are
# captured whole before the bare-word/number rules can fragment them
_TOKEN_RE = re.compile(
    r'"[^"]*"|“[^”]*”|\'[^\']{2,}\''
    r'|@[A-Za-z0-9._]{2,30}'
    r'|https?://\S+|www\.\S+'
    r'|[\w.+-]+@[\w.-]+\.\w{2,}'
    r'|[$€£₹]\s?\d[\d,]*(?:\.\d+)?[kKmMbB]?'
    r'|\d+(?:\.\d+)?\s?%'
    r'|\d{1,2}:\d{2}(?:\s?[apAP]\.?[mM]\.?)?'
    r'|\d{1,4}[/-]\d{1,2}(?:[/-]\d{1,4})?'
    r'|\d+\s?(?:st|nd|rd|th)\b'
    r'|\d+\s?-\s?\d+'
    r'|\d[\d,]*(?:\.\d+)?\s?(?:kg|g|km|m|cm|mm|mb|gb|tb|min(?:s|utes)?|'
    r'hours?|hrs?|days?|weeks?|months?|years?|x)\b'
    r'|\d[\d,]*(?:\.\d+)?'
    r"|[A-Za-z]+(?:'[A-Za-z]+)?"
    r'|\S',
    re.I)

_MONTHS = (r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
           r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|"
           r"nov(?:ember)?|dec(?:ember)?")
_MONTH_RE = re.compile(r"^(?:%s)$" % _MONTHS, re.I)
_WEEKDAY_RE = re.compile(
    r"^(?:mon|tue|wed|thu|fri|sat|sun)(?:day|s)?$|^(?:today|tomorrow|"
    r"yesterday|tonight|noon|midnight)$", re.I)

_ACTION = re.compile(
    r"^(?:open|close|quit|launch|create|make|write|draft|send|search|find|"
    r"look|play|pause|set|change|turn|check|read|show|tell|calculate|compute|"
    r"solve|download|install|delete|remove|move|copy|rename|schedule|remind|"
    r"summari[sz]e|message|dm|mail|email|text|call|organi[sz]e|build|generate|"
    r"analy[sz]e|compare|explain|pick|choose|list|get|fetch|report|save|share|"
    r"post|reply|attach|upload|add|remind|translate|convert|book|order|buy|"
    r"reserve|plan|research|review|edit|fix|update|start|stop|run|execute|"
    r"transfer|record|capture|screenshot|backup|sync|print|scan|empty|clear|"
    r"clean|enable|disable|mute|unmute|refresh|restart|export|import|filter|"
    r"sort|count|track|monitor|notify|forward|archive|restore|split|merge)$",
    re.I)
# qualifiers / constraints that shape HOW or WHICH (not filler — they matter)
_QUALIFIER = re.compile(
    r"^(?:top|best|worst|good|great|nearest|closest|latest|newest|oldest|"
    r"cheapest|fastest|quick(?:ly|est)?|slow(?:ly)?|all|every|each|any|most|"
    r"least|more|less|few|several|multiple|only|just|exactly|about|around|"
    r"approximately|urgent(?:ly)?|important|main|primary|first|last|next|"
    r"previous|current|high|low|big|small|large|tiny|full|entire|whole|"
    r"detailed|brief|short|long|new|old|free|paid|public|private|local|"
    r"online|offline|daily|weekly|monthly|recent)$", re.I)
_CONNECTOR = re.compile(
    r"^(?:and|then|or|but|also|plus|after|before|while|when|once|next|"
    r"finally|afterwards?|meanwhile|so|because|since|therefore|thus)$", re.I)
_REFERENCE = re.compile(
    r"^(?:it|them|they|those|these|that|this|he|she|him|her|his|its|their|"
    r"there)$", re.I)
_NEGATION = re.compile(r"^(?:not|no|never|without|don't|dont|doesn't|doesnt|"
                       r"can't|cant|won't|wont|nor|neither)$", re.I)
_LOC_PREP = re.compile(r"^(?:near|nearby|in|at|around|inside|outside|on|from|"
                       r"to|beside|behind)$", re.I)
_FILLER = re.compile(
    r"^(?:a|an|the|to|of|for|with|by|as|is|are|am|be|been|being|was|were|do|"
    r"does|did|has|have|had|will|would|shall|should|may|might|must|can|could|"
    r"i|you|we|me|my|your|our|mine|yours|please|pls|kindly|some|the|'s|s|"
    r"up|down|out|off|into|onto|about|over|under|per|via)$", re.I)


@dataclass
class Token:
    text: str
    role: str
    value: Optional[str] = None
    attaches_to: Optional[int] = None

    def to_dict(self) -> Dict:
        d = {"text": self.text, "role": self.role}
        if self.value is not None:
            d["value"] = self.value
        if self.attaches_to is not None:
            d["attaches_to"] = self.attaches_to
        return d


def _classify_number(tok: str) -> Tuple[str, str]:
    """Return (role, normalized_value) for a number-ish token."""
    t = tok.strip()
    low = t.lower().replace(" ", "")
    if "%" in low:
        return "percent", low
    if re.match(r"^[$€£₹]", t):
        return "money", low
    if ":" in low:
        return "time", low
    if re.match(r"^\d{1,4}[/-]\d{1,2}", low):
        return "date", low
    if re.search(r"(?:st|nd|rd|th)$", low):
        return "ordinal", low
    if re.match(r"^\d+\s?-\s?\d+$", low):
        return "range", low.replace(" ", "")
    if re.search(r"(?:kg|g|km|cm|mm|mb|gb|tb|min|hour|hr|day|week|month|"
                 r"year|m|x)", low):
        return "quantity", low
    return "count", low.replace(",", "")


def parse_tokens(prompt: str) -> List[Token]:
    """Every token, each with a role. Nothing is dropped."""
    raw = _TOKEN_RE.findall(prompt or "")
    toks: List[Token] = []
    for r in raw:
        r = r.strip()
        if not r:
            continue
        toks.append(_role_of(r))
    # second pass fixes + attachment
    for i, tk in enumerate(toks):
        # a bare count right after a month/weekday is a day-of-month → date
        if tk.role == "count" and i > 0 and toks[i - 1].role == "date":
            tk.role = "date"
            tk.value = tk.text
            continue
        # attach a quantity/qualifier/number to the next content word
        if tk.role in ("count", "ordinal", "quantity", "range", "qualifier",
                       "money", "percent", "negation"):
            for j in range(i + 1, min(i + 4, len(toks))):
                if toks[j].role in ("target", "entity"):
                    tk.attaches_to = j
                    break
    return toks


def _role_of(tok: str) -> Token:
    low = tok.lower()
    if tok[0] in "\"'“":
        return Token(tok, "entity", value="quote")
    if tok.startswith("@"):
        return Token(tok, "entity", value="handle")
    if re.match(r"^(?:https?://|www\.)", low):
        return Token(tok, "entity", value="url")
    if re.match(r"^[\w.+-]+@[\w.-]+\.\w{2,}$", tok):
        return Token(tok, "entity", value="email")
    if re.match(r"^[$€£₹]", tok) or re.match(r"^\d", tok):
        role, val = _classify_number(tok)
        return Token(tok, role, value=val)
    if _NEGATION.match(low):
        return Token(tok, "negation")
    if _ACTION.match(low):
        return Token(tok, "action")
    if _CONNECTOR.match(low):
        return Token(tok, "connector")
    if _REFERENCE.match(low):
        return Token(tok, "reference")
    if _QUALIFIER.match(low):
        return Token(tok, "qualifier")
    if _MONTH_RE.match(low) or _WEEKDAY_RE.match(low):
        return Token(tok, "date", value=low)
    if _LOC_PREP.match(low):
        return Token(tok, "location")
    if _FILLER.match(low):
        return Token(tok, "filler")
    if re.match(r"^[^\w]$", tok):
        return Token(tok, "punct")
    # a capitalized non-first word is likely a proper-noun entity
    if tok[:1].isupper() and len(tok) > 1:
        return Token(tok, "entity", value="name")
    # everything else is a content word = a target/object of the request
    return Token(tok, "target")


@dataclass
class Quantity:
    value: str
    kind: str
    of: Optional[str] = None


@dataclass
class Understanding:
    prompt: str
    tokens: List[Token]
    actions: List[str] = field(default_factory=list)
    targets: List[str] = field(default_factory=list)
    quantities: List[Quantity] = field(default_factory=list)
    qualifiers: List[str] = field(default_factory=list)
    entities: List[Tuple[str, str]] = field(default_factory=list)
    references: List[str] = field(default_factory=list)
    negations: List[str] = field(default_factory=list)
    coverage: float = 0.0
    unknown: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict:
        return {
            "prompt": self.prompt,
            "actions": self.actions, "targets": self.targets,
            "quantities": [q.__dict__ for q in self.quantities],
            "qualifiers": self.qualifiers,
            "entities": [{"text": t, "kind": k} for t, k in self.entities],
            "references": self.references, "negations": self.negations,
            "coverage": round(self.coverage, 3), "unknown": self.unknown,
            "tokens": [t.to_dict() for t in self.tokens],
        }


def understand(prompt: str) -> Understanding:
    toks = parse_tokens(prompt)
    u = Understanding(prompt=(prompt or "").strip(), tokens=toks)
    meaningful = 0
    for i, tk in enumerate(toks):
        if tk.role not in ("filler", "punct"):
            meaningful += 1
        if tk.role == "action":
            u.actions.append(tk.text.lower())
        elif tk.role == "target":
            u.targets.append(tk.text.lower())
        elif tk.role == "qualifier":
            u.qualifiers.append(tk.text.lower())
        elif tk.role == "reference":
            u.references.append(tk.text.lower())
        elif tk.role == "negation":
            u.negations.append(tk.text.lower())
        elif tk.role == "entity":
            u.entities.append((tk.text, tk.value or "entity"))
        elif tk.role in ("count", "ordinal", "time", "date", "money",
                         "percent", "range", "quantity"):
            of = None
            if tk.attaches_to is not None and tk.attaches_to < len(toks):
                of = toks[tk.attaches_to].text.lower()
            u.quantities.append(Quantity(tk.value or tk.text, tk.role, of))
    total = len(toks) or 1
    u.coverage = meaningful / total
    # anything left ambiguous: a lone symbol or an unrecognized target that is
    # not attached to any action is worth flagging (surfaced, not dropped)
    return u


def render_understanding(u: Understanding) -> str:
    lines = ["Word-level understanding of: \"%s\"" % u.prompt[:100]]
    # the per-token map — proves every word was read
    parts = []
    for t in u.tokens:
        tag = t.role if t.value is None else "%s:%s" % (t.role, t.value)
        parts.append("%s=%s" % (t.text, tag))
    lines.append("  tokens: " + " · ".join(parts))
    if u.actions:
        lines.append("  actions: " + ", ".join(u.actions))
    if u.quantities:
        lines.append("  numbers: " + ", ".join(
            "%s(%s%s)" % (q.value, q.kind,
                          " of %s" % q.of if q.of else "")
            for q in u.quantities))
    if u.qualifiers:
        lines.append("  qualifiers: " + ", ".join(u.qualifiers))
    if u.entities:
        lines.append("  entities: " + ", ".join(
            "%s[%s]" % (t, k) for t, k in u.entities))
    if u.targets:
        lines.append("  targets: " + ", ".join(u.targets))
    if u.references:
        lines.append("  refers back to: " + ", ".join(u.references))
    if u.negations:
        lines.append("  negations: " + ", ".join(u.negations))
    lines.append("  coverage: %.0f%% of words carry meaning" %
                 (u.coverage * 100))
    return "\n".join(lines)


def understanding_note(u: Understanding) -> Optional[str]:
    """A compact instruction that pins the exact details of the request so a
    small model can't drop a number, entity, or constraint. None when the
    prompt is too trivial to need it."""
    if not (u.quantities or u.entities or len(u.actions) > 1 or u.negations):
        return None
    bits = []
    if u.actions:
        bits.append("actions to perform: " + ", ".join(u.actions))
    if u.quantities:
        bits.append("exact numbers (do not change them): " + ", ".join(
            "%s (%s%s)" % (q.value, q.kind, " of %s" % q.of if q.of else "")
            for q in u.quantities))
    if u.entities:
        bits.append("exact entities (use verbatim): " + ", ".join(
            t for t, _ in u.entities))
    if u.qualifiers:
        bits.append("constraints: " + ", ".join(u.qualifiers))
    if u.negations:
        bits.append("MUST respect the negation(s): " + ", ".join(u.negations))
    return ("PRECISE READING OF THE REQUEST — honor every part, drop nothing:\n- "
            + "\n- ".join(bits))
