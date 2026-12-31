"""Cognition graph engine — Yasumi's prompt-decomposition "brain".

Given any request, it breaks the request into a graph of connected thoughts:
each node is one sub-task, tagged with the CAPABILITY it needs and the concrete
TOOL that handles it, and linked to the nodes it depends on. The graph is then
topologically ordered into an execution plan, with independent branches marked
as parallelizable — so a compound request is understood as a structure of
commands, not a flat wall of text.

It is a real decomposition/planning engine, not magic: it turns "find the top
restaurants near me, pick three, and email them to myself" into

    [1] answer_online : find top restaurants near me
    [2] reason        : pick the three best            (needs 1)
    [3] compose_email : email the three to myself      (needs 2)
    order: 1 → 2 → 3

Decomposition uses the LLM (strict JSON) when available, with a deterministic
connector/verb splitter as a always-there fallback, so it degrades to a usable
plan even when the local model returns junk. Every node's capability is mapped
to an actual registered tool, so the plan the agent loop executes is grounded
in what Yasumi can really do.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

# capability → (matching regex, concrete tool or None for pure reasoning).
# Order matters: the FIRST match wins, so put the more specific intents first.
_CAPABILITIES: List[Tuple[str, str, Optional[str]]] = [
    ("app_search", r"\bsearch\b[^.]*\b(?:on|in)\s+(?:instagram|insta|ig|"
     r"whatsapp|gmail|e-?mail|inbox)\b|\bfind\b[^.]*\bon\s+(?:instagram|"
     r"whatsapp)\b", "app_search"),
    ("messaging", r"\b(?:dm|message|msg|text|whatsapp|instagram\s+dm)\b|"
     r"\b(?:e-?mail|compose|reply)\b(?![^.]*\bsearch\b)|\bsend\b[^.]*\bto\b",
     "send_message"),
    ("media", r"\b(?:play|pause|resume|stop|skip|unpause|put on|queue|seek|jump|lyrics?)\b"
     r"[^.]*\b(?:song|track|music|video|playlist|album|artist|blessed|spotify|apple music|music app)\b",
     "play_apple_music"),
    ("math", r"\bcalculat|comput|\bsolve\b|\d+\s*[-+*/x]\s*\d+|equation|"
     r"integral|derivative|factorial|square root|percentage of\b", "calculate"),
    ("web_lookup", r"\b(?:search|find|look\s*up|google|weather|news|price|"
     r"cost|who\s+(?:is|won)|what\s+is|how\s+(?:many|much|old)|latest|"
     r"current|near\s+me|restaurants?|population)\b", "answer_online"),
    # file_code BEFORE system_data: "write a python script to rename files" is
    # a code-writing task, even though it mentions renaming files
    ("file_code", r"\b(?:write|create|make|build|generate|save|draft)\b"
     r"[^.]*\b(?:file|document|docx|essay|report|letter|code|script|html|"
     r"css|javascript|python|webpage|website|app|game|program|\.py|\.html|"
     r"\.js)\b", "write_file"),
    ("system_data", r"\b(?:powershell|pwsh)\b|\b(?:organi[sz]e|rename|move|"
     r"copy|delete|sort)\b[^.]*\b(?:files?|folder|downloads?|photos?)\b|"
     r"\b(?:json|csv|system\s+info|disk|memory|cpu)\b", "run_powershell"),
    ("app_control", r"\b(?:open|launch|quit|close|play|pause|volume|"
     r"brightness|screenshot|take\s+a\s+note|notes?|finder|safari|"
     r"system\s+settings|music|spotify)\b", "run_applescript"),
    ("reason", r".*", None),   # catch-all: pure thinking / synthesis / answer
]

_TOOL_LABEL = {
    "answer_online": "answer_online", "write_file": "write_file",
    "run_powershell": "run_powershell", "run_applescript": "run_applescript",
    "app_search": "app_search", "send_message": "send_message",
    "play_apple_music": "play_apple_music",
    "calculate": "calculate", None: "reason",
}

# clause boundaries for the deterministic splitter
_CONNECTORS = re.compile(
    r"\s*(?:,?\s*(?:and\s+then|then|after\s+that|afterwards?|next|"
    r"followed\s+by|finally|and\s+also|also|;)\s+|,\s+and\s+|\s+&\s+)\s*",
    re.I)
_NUMBERED = re.compile(r"(?m)^\s*\d+[.)]\s+")
_ACTION_VERB = re.compile(
    r"\b(open|close|quit|create|make|write|draft|send|search|find|play|set|"
    r"change|turn|check|read|show|calculate|compute|solve|download|install|"
    r"delete|move|copy|rename|schedule|remind|tell|summari[sz]e|look|message|"
    r"mail|email|text|organi[sz]e|build|generate|analy[sz]e|compare|explain|"
    r"dm|post|share|reply|attach|upload|pick|list|get|fetch|report|save|"
    r"research|review|edit|fix|update|transfer|record|capture|backup|sync|"
    r"print|scan|translate|convert|book|order|buy|reserve|plan|start|stop|"
    r"run|execute|export|import|filter|sort|track|monitor|forward|archive)\b",
    re.I)
# weak clause join used only when a strong connector didn't split but the
# text clearly holds two actions ("organize downloads AND tell me the size")
_WEAK_SPLIT = re.compile(r"\s+and\s+(?=\w)|,\s+(?=\w)", re.I)


def classify(task: str) -> Tuple[str, Optional[str]]:
    """(capability, tool) for one sub-task, by the taxonomy above."""
    t = (task or "").lower()
    for cap, pat, tool in _CAPABILITIES:
        if re.search(pat, t):
            return cap, tool
    return "reason", None


@dataclass
class ThoughtNode:
    id: int
    task: str
    capability: str
    tool: Optional[str]
    depends_on: List[int] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "task": self.task,
                "capability": self.capability, "tool": self.tool,
                "depends_on": list(self.depends_on)}


@dataclass
class CognitionGraph:
    prompt: str
    nodes: List[ThoughtNode]
    order: List[int]
    parallel_groups: List[List[int]]
    source: str

    def render_tree(self) -> str:
        by_id = {n.id: n for n in self.nodes}
        lines = ["Thought graph for: \"%s\"" % self.prompt[:120]]
        for nid in self.order:
            n = by_id[nid]
            dep = (" (needs %s)" % ", ".join("#%d" % d for d in n.depends_on)
                   ) if n.depends_on else ""
            lines.append("  [%d] %-14s %s%s"
                         % (n.id, n.tool or n.capability, n.task, dep))
        if len(self.order) > 1:
            flow = " → ".join("#%d" % i for i in self.order)
            lines.append("  order: %s" % flow)
        if any(len(g) > 1 for g in self.parallel_groups):
            par = " | ".join("{%s}" % ",".join("#%d" % i for i in g)
                             for g in self.parallel_groups)
            lines.append("  branches (│ = parallel): %s" % par)
        return "\n".join(lines)

    def plan_injection(self) -> str:
        by_id = {n.id: n for n in self.nodes}
        steps = []
        for k, nid in enumerate(self.order, 1):
            n = by_id[nid]
            after = (" — after %s" % ", ".join("step %d" %
                     (self.order.index(d) + 1) for d in n.depends_on)
                     ) if n.depends_on else ""
            tool = ("call %s" % n.tool) if n.tool else "reason/answer directly"
            steps.append("%d. %s: %s%s" % (k, tool, n.task, after))
        return (_COGNITION_HEADER + "\n" + "\n".join(steps))

    def to_dict(self) -> Dict[str, Any]:
        return {"prompt": self.prompt, "source": self.source,
                "nodes": [n.to_dict() for n in self.nodes],
                "order": self.order, "parallel_groups": self.parallel_groups}


_COGNITION_HEADER = (
    "COGNITION PLAN — you decomposed this request into connected steps. "
    "Execute each with the named tool, honoring the dependencies; steps with "
    "no dependency between them can be done in any order:")

_DECOMP_PROMPT = (
    "Decompose the user's request into a MINIMAL graph of sub-tasks. Output "
    "ONLY a JSON array, no prose. Each element: {\"id\": int (from 1), "
    "\"task\": short imperative (<=14 words), \"needs\": one of "
    "[web_lookup, file_code, system_data, app_control, messaging, app_search, "
    "math, reason], \"depends_on\": [ids that must finish first]}. Use ONE "
    "node for a simple request. Keep it tight — no more than 8 nodes. Do not "
    "invent steps the user didn't ask for."
)

_MAX_NODES = 12


class CognitionEngine:
    """Turns a prompt into a CognitionGraph. LLM decomposition with a
    deterministic fallback; both grounded in the real tool taxonomy."""

    def __init__(self, llm=None) -> None:
        self.llm = llm

    def process(self, prompt: str) -> CognitionGraph:
        prompt = (prompt or "").strip()
        nodes = self._decompose_llm(prompt) if self.llm else []
        source = "llm"
        if not nodes:
            nodes = self._decompose_fallback(prompt)
            source = "fallback"
        nodes = self._sanitize(nodes)
        order, groups = self._schedule(nodes)
        return CognitionGraph(prompt, nodes, order, groups, source)

    def _decompose_llm(self, prompt: str) -> List[ThoughtNode]:
        try:
            # cap generation: a task decomposition is a short JSON array, and
            # this runs BEFORE the user's answer streams, so an uncapped plan
            # would just add dead wait time up front.
            raw = self.llm.complete(
                [{"role": "system", "content": _DECOMP_PROMPT},
                 {"role": "user", "content": prompt}],
                temperature=0.1, num_predict=256) or ""
        except Exception:
            return []
        arr = _extract_json_array(raw)
        if not arr:
            return []
        nodes: List[ThoughtNode] = []
        for item in arr[:_MAX_NODES]:
            if not isinstance(item, dict):
                continue
            try:
                nid = int(item.get("id"))
            except (TypeError, ValueError):
                continue
            task = str(item.get("task") or "").strip()
            if not task:
                continue
            needs = str(item.get("needs") or "").strip().lower()
            deps = item.get("depends_on") or []
            deps = [int(d) for d in deps if _is_int(d)]
            # The LLM is good at STRUCTURE (splitting + dependencies) but
            # unreliable at the capability tag on a small model — it tagged a
            # whole plan "app_control". So the keyword classifier is
            # authoritative for the tool; the LLM's `needs` is used only when
            # the task is pure reasoning (classifier returns the catch-all).
            kw_cap, kw_tool = classify(task)
            if kw_cap != "reason":
                cap, tool = kw_cap, kw_tool
            else:
                cap, tool = _cap_from_needs(needs, task)
            nodes.append(ThoughtNode(nid, task, cap, tool, deps))
        return nodes

    def _decompose_fallback(self, prompt: str) -> List[ThoughtNode]:
        # numbered list wins; else split on strong connectors
        if _NUMBERED.search(prompt):
            parts = [p.strip() for p in _NUMBERED.split(prompt) if p.strip()]
        else:
            parts = [p.strip() for p in _CONNECTORS.split(prompt) if p.strip()]
        # keep only clauses that carry an action or real content
        clauses = [p for p in parts if len(p) > 2]
        if not clauses:
            clauses = [prompt]
        nodes: List[ThoughtNode] = []
        prev_id: Optional[int] = None
        for i, clause in enumerate(clauses[:_MAX_NODES], 1):
            cap, tool = classify(clause)
            # sequential dependency unless the clause reads as independent
            deps = [prev_id] if (prev_id is not None
                                 and _depends_on_prev(clause)) else []
            nodes.append(ThoughtNode(i, clause, cap, tool, deps))
            prev_id = i
        return nodes

    def _sanitize(self, nodes: List[ThoughtNode]) -> List[ThoughtNode]:
        if not nodes:
            return [ThoughtNode(1, "answer the request", "reason", None, [])]
        ids = {n.id for n in nodes}
        # drop self/broken deps, then break any cycles by keeping only deps
        # that point to a STRICTLY smaller id (a valid DAG order always exists
        # for the decomposition we ask for; this guarantees acyclicity)
        for n in nodes:
            n.depends_on = sorted({d for d in n.depends_on
                                   if d in ids and d != n.id and d < n.id})
        return nodes

    def _schedule(self, nodes: List[ThoughtNode]
                  ) -> Tuple[List[int], List[List[int]]]:
        """Kahn topological sort → linear order + parallel level groups."""
        by_id = {n.id: n for n in nodes}
        indeg = {n.id: len(n.depends_on) for n in nodes}
        # nodes that each node feeds into
        children: Dict[int, List[int]] = {n.id: [] for n in nodes}
        for n in nodes:
            for d in n.depends_on:
                children[d].append(n.id)
        order: List[int] = []
        groups: List[List[int]] = []
        ready = sorted([nid for nid, d in indeg.items() if d == 0])
        while ready:
            groups.append(list(ready))
            nxt: List[int] = []
            for nid in ready:
                order.append(nid)
                for c in children[nid]:
                    indeg[c] -= 1
                    if indeg[c] == 0:
                        nxt.append(c)
            ready = sorted(nxt)
        # any leftover (shouldn't happen after _sanitize) appended in id order
        for nid in sorted(by_id):
            if nid not in order:
                order.append(nid)
                groups.append([nid])
        return order, groups


def _is_int(v: Any) -> bool:
    try:
        int(v)
        return True
    except (TypeError, ValueError):
        return False


def _extract_json_array(text: str) -> Optional[list]:
    """Pull the first JSON array out of a possibly-chatty LLM reply."""
    if not text:
        return None
    start = text.find("[")
    if start == -1:
        return None
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "[":
            depth += 1
        elif text[i] == "]":
            depth -= 1
            if depth == 0:
                chunk = text[start:i + 1]
                try:
                    val = json.loads(chunk)
                    return val if isinstance(val, list) else None
                except ValueError:
                    return None
    return None


_NEEDS_MAP = {
    "web_lookup": ("web_lookup", "answer_online"),
    "file_code": ("file_code", "write_file"),
    "system_data": ("system_data", "run_powershell"),
    "app_control": ("app_control", "run_applescript"),
    "messaging": ("messaging", "send_message"),
    "app_search": ("app_search", "app_search"),
    "math": ("math", "calculate"),
    "reason": ("reason", None),
}


def _cap_from_needs(needs: str, task: str) -> Tuple[str, Optional[str]]:
    if needs in _NEEDS_MAP:
        return _NEEDS_MAP[needs]
    return classify(task)   # LLM gave an unknown tag → fall back to keywords


# a clause depends on the previous one when it refers back to its result
_BACKREF = re.compile(
    r"\b(?:it|them|that|those|these|the\s+(?:result|list|file|note|email|"
    r"answer|output|ones?)|based\s+on|using\s+(?:it|that|the)|from\s+(?:it|"
    r"that|the)|and\s+(?:send|email|save|share|post)\s+(?:it|them))\b", re.I)


def _depends_on_prev(clause: str) -> bool:
    # a back-reference means it needs the prior step's output; otherwise treat
    # it as an independent branch (parallelizable). Default to sequential for
    # imperative verbs that usually consume prior context ("email …").
    return bool(_BACKREF.search(clause))


# recursive intent segmentation — break a prompt into smaller and smaller
# pieces down to atomic intents, extracting the intent + entities + context
# of each. This is the "understand to the tiniest intent and context level"
# layer; the graph engine above turns intents into an executable plan.

# stop-words we don't treat as entities
_ENT_STOP = frozenset("""
the a an to on in of for and or my me i you your it that this with please into
from at as is are be do so then also next after that whose has have will would
could should can if when where how what why who
""".split())


@dataclass
class IntentSegment:
    text: str
    intent: str
    entities: List[str]
    context_refs: List[str]
    depth: int
    atomic: bool
    children: List["IntentSegment"] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"text": self.text, "intent": self.intent,
                "entities": self.entities, "context_refs": self.context_refs,
                "depth": self.depth, "atomic": self.atomic,
                "children": [c.to_dict() for c in self.children]}


_ENTITY_PATTERNS = [
    re.compile(r"@[A-Za-z0-9._]{2,30}"),
    re.compile(r"[\"'“”][^\"'“”]{1,80}[\"'“”]"),
    re.compile(r"\b\d[\d,.:/-]*\b"),
    re.compile(r"\b(?:https?://|www\.)\S+"),
    re.compile(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?\b"),
]
_CTX_REF = re.compile(
    r"\b(?:it|them|those|these|that|this|the\s+(?:result|list|file|note|"
    r"email|answer|output|previous|above|last\s+one))\b", re.I)


def _extract_intent(clause: str) -> str:
    """The action verb + a few following words = the intent core."""
    m = _ACTION_VERB.search(clause)
    if not m:
        # no verb → the clause itself is the intent (a question / noun phrase)
        return clause.strip()[:60]
    tail = clause[m.start():].strip()
    words = tail.split()
    return " ".join(words[:5])[:60]


def _extract_entities(clause: str) -> List[str]:
    ents: List[str] = []
    for pat in _ENTITY_PATTERNS:
        for mm in pat.findall(clause):
            e = mm.strip().strip("\"'“”")
            low = e.lower()
            if e and low not in _ENT_STOP and e not in ents and len(e) < 60:
                ents.append(e)
    return ents[:8]


def _split_clauses(text: str) -> List[str]:
    if _NUMBERED.search(text):
        parts = _NUMBERED.split(text)
    else:
        parts = _CONNECTORS.split(text)
    parts = [p.strip() for p in parts if p and p.strip() and len(p.strip()) > 2]
    # strong connectors didn't split, but there are ≥2 actions → try a weak
    # split on " and "/comma. Require ≥2 verb-bearing chunks to CONFIRM the
    # split (so "bread and butter" stays whole), but then keep ALL chunks so
    # a clause whose verb we don't recognize is never silently dropped.
    if len(parts) <= 1 and len(_ACTION_VERB.findall(text)) > 1:
        weak = [p.strip() for p in _WEAK_SPLIT.split(text) if p.strip()]
        verb_parts = [p for p in weak if _ACTION_VERB.search(p)]
        if len(verb_parts) > 1:
            return weak
    return parts


def _segment(text: str, depth: int, max_depth: int) -> IntentSegment:
    text = text.strip()
    verbs = _ACTION_VERB.findall(text)
    # atomic when: at max depth, or a single action, or too short to split
    children: List[IntentSegment] = []
    if depth < max_depth and len(verbs) > 1:
        parts = _split_clauses(text)
        if len(parts) > 1:
            children = [_segment(p, depth + 1, max_depth) for p in parts]
    atomic = not children
    return IntentSegment(
        text=text[:160],
        intent=_extract_intent(text),
        entities=_extract_entities(text),
        context_refs=sorted(set(m.lower() for m in _CTX_REF.findall(text))),
        depth=depth, atomic=atomic, children=children)


def deep_segment(prompt: str, max_depth: int = 3) -> IntentSegment:
    """Recursively break `prompt` into smaller intents until atomic."""
    return _segment((prompt or "").strip(), 0, max_depth)


def render_intents(seg: IntentSegment) -> str:
    """An indented intent tree, deepest intents last."""
    lines: List[str] = []

    def walk(s: IntentSegment) -> None:
        pad = "  " * s.depth
        tag = "•" if s.atomic else "▸"
        ent = (" {%s}" % ", ".join(s.entities)) if s.entities else ""
        ctx = (" ←%s" % ",".join(s.context_refs)) if s.context_refs else ""
        if s.depth == 0:
            lines.append("Intent breakdown: \"%s\"" % s.text[:90])
        else:
            lines.append("%s%s intent: %s%s%s" % (pad, tag, s.intent, ent, ctx))
        for c in s.children:
            walk(c)

    walk(seg)
    # count atomic leaves
    def leaves(s: IntentSegment) -> int:
        return 1 if s.atomic else sum(leaves(c) for c in s.children)
    lines.append("  → %d atomic intent(s)" % leaves(seg))
    return "\n".join(lines)
