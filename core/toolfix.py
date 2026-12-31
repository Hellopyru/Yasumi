"""Tool-call repair — turn a model's near-miss into a working call.

qwen2.5:7b scores 44.7 on BFCL: it gets a tool call outright right less than
half the time. But the failures are not random — they cluster into a handful
of near-misses that a human reading them would fix instantly:

    play_youtube_video  →  play_youtube      (invented a longer name)
    openApp             →  open_app          (wrong case convention)
    open_apps           →  open_app          (pluralised)
    {"q": "lofi"}       →  {"query": "lofi"} (synonym for the parameter)
    {"path": …}         →  {"filename": …}   (synonym again)

Today every one of those is rejected with a corrective message, and the model
has to take another full turn to fix it — several seconds each, on a request
that was already understood. This module repairs the recoverable ones in
microseconds, before they ever cost a round-trip.

The rule is strictness, not cleverness: repair only when the intent is
UNAMBIGUOUS — an exact normalized match, a single close fuzzy match, or a
known alias. If two candidates tie, or nothing is close, we change nothing and
let the existing corrective error do its job. A wrong repair is worse than an
honest retry, because it would silently run the wrong tool.
"""

from __future__ import annotations

import difflib
import re
from typing import Any, Dict, List, Optional, Tuple

# Parameter synonyms models reach for. Mapped per-target so we only rename a
# key when the tool genuinely wants the canonical name and lacks the alias.
_ARG_ALIASES: Dict[str, Tuple[str, ...]] = {
    "query":      ("q", "search", "search_query", "term", "keywords", "text",
                   "prompt", "song", "track", "video", "title"),
    "filename":   ("path", "file", "file_name", "filepath", "file_path",
                   "name", "dest", "destination"),
    "content":    ("text", "body", "data", "contents", "code", "payload"),
    "message":    ("text", "msg", "body", "content", "said", "saying"),
    "to":         ("recipient", "target", "contact", "who", "person", "user"),
    "app":        ("application", "app_name", "name", "program"),
    "url":        ("link", "href", "address", "website", "site"),
    "command":    ("cmd", "shell", "script", "line"),
    "script":     ("code", "command", "cmd", "source"),
    "expression": ("expr", "equation", "formula", "math", "calculation"),
    "goal":       ("task", "objective", "instruction", "request"),
    "subject":    ("title", "topic", "header"),
    "request":    ("prompt", "instruction", "task", "text"),
    "symbol":     ("ticker", "stock", "code"),
    "service":    ("platform", "provider", "app", "on"),
}

_FUZZY_FLOOR = 0.72       # below this, don't guess a tool name
_FUZZY_MARGIN = 0.08      # top match must beat the runner-up by this much

# Tools whose misfire is destructive or outward-facing. The precise tiers
# (exact / normalized / substring) may still land on these — "run_shel" really
# does mean run_shell — but the loose fuzzy tier is never allowed to GUESS its
# way into one. Callers pass this via `protect`; the caller's confirmation gate
# is still the real safety net (see core/yasumi.py run_tool).
# Keep in step with core.yasumi._CONFIRM_TOOLS (the Allow/Deny set) plus the
# outward-facing tools that reach the network, other people, or system state.
# tests/test_integrity.py asserts this stays a superset of _CONFIRM_TOOLS.
PROTECTED = frozenset({
    # confirmation-gated: arbitrary code / disk writes
    "run_shell", "run_powershell", "run_python", "run_cpp", "write_file",
    "autonomous_agent",
    # outward-facing or system-mutating
    "run_applescript", "compose_email", "send_message", "instagram_dm",
    "set_system_setting", "quit_app", "sleep_display", "open_url",
})


def _norm(name: str) -> str:
    """camelCase / kebab / spaces / plural → a comparable canonical form."""
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(name or ""))
    s = re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")
    # crude de-pluralisation: open_apps → open_app
    return re.sub(r"s$", "", s)


def resolve_tool(name: str, known: List[str],
                 protect: "frozenset[str] | set[str] | tuple" = ()
                 ) -> Optional[str]:
    """The real tool the model meant, or None if it isn't clear.

    Tiers, strictest first: exact → normalized-equal → unique substring →
    a clearly-winning fuzzy match. Ties always return None.

    `protect` names tools the fuzzy tier must never guess into (the earlier,
    precise tiers still may — a substring match is evidence, not a guess)."""
    raw = str(name or "").strip()
    if not raw:
        return None
    if raw in known:
        return raw

    target = _norm(raw)
    if not target:
        return None

    # normalized equality — catches openApp/open-app/Open App/open_apps
    exact = [k for k in known if _norm(k) == target]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        return None

    # containment either way — play_youtube_video ⊃ play_youtube
    contained = [k for k in known
                 if _norm(k) in target or target in _norm(k)]
    if len(contained) == 1:
        return contained[0]
    if len(contained) > 1:
        # prefer the longest shared prefix, but only if it wins outright
        scored = sorted(contained,
                        key=lambda k: len(_common_prefix(_norm(k), target)),
                        reverse=True)
        best = len(_common_prefix(_norm(scored[0]), target))
        second = len(_common_prefix(_norm(scored[1]), target))
        return scored[0] if best > second else None

    # fuzzy, with a required margin over the runner-up. Destructive tools are
    # excluded here: a 0.72 hunch is not enough to reach for a shell.
    ranked = sorted(
        ((difflib.SequenceMatcher(None, _norm(k), target).ratio(), k)
         for k in known if k not in protect), reverse=True)
    if not ranked:
        return None
    top_score, top_name = ranked[0]
    runner = ranked[1][0] if len(ranked) > 1 else 0.0
    if top_score >= _FUZZY_FLOOR and (top_score - runner) >= _FUZZY_MARGIN:
        return top_name
    return None


def _common_prefix(a: str, b: str) -> str:
    out = []
    for x, y in zip(a, b):
        if x != y:
            break
        out.append(x)
    return "".join(out)


def repair_args(args: Dict[str, Any], properties: Dict[str, Any],
                required: List[str]) -> Tuple[Dict[str, Any], List[str]]:
    """Rename aliased keys onto the parameters this tool actually declares.

    Returns (args, notes). Only renames when the canonical name is a real
    parameter, is currently missing, and the alias is present — so a tool that
    legitimately takes `text` keeps its `text`."""
    if not isinstance(args, dict):
        return args, []
    fixed = dict(args)
    notes: List[str] = []
    prop_names = set(properties or {})

    for canonical, aliases in _ARG_ALIASES.items():
        if canonical not in prop_names or canonical in fixed:
            continue
        for alias in aliases:
            if alias in fixed and alias not in prop_names:
                fixed[canonical] = fixed.pop(alias)
                notes.append("%s→%s" % (alias, canonical))
                break

    # last resort: exactly one required slot still empty and exactly one
    # unrecognised value supplied — the model named the parameter wrongly but
    # gave us the right value, so move it across.
    missing = [r for r in (required or [])
               if r not in fixed or fixed.get(r) in (None, "")]
    if len(missing) == 1:
        strays = [k for k in fixed if k not in prop_names]
        if len(strays) == 1:
            val = fixed.pop(strays[0])
            if isinstance(val, (str, int, float)) and str(val).strip():
                fixed[missing[0]] = val
                notes.append("%s→%s" % (strays[0], missing[0]))

    return fixed, notes


def repair_call(name: str, args: Any, known_tools: List[str],
                schema_for: Any,
                protect: "frozenset[str] | set[str] | tuple" = PROTECTED
                ) -> Tuple[str, Any, List[str]]:
    """Repair a whole (name, args) pair. `schema_for(tool)` returns that
    tool's JSON-schema `parameters` dict, or None.

    Returns (name, args, notes). `notes` is empty when nothing was changed,
    so callers can tell a repaired call from a clean one.

    IMPORTANT for callers: repair must run BEFORE any confirmation/permission
    gate, so the gate sees the tool that will actually execute."""
    notes: List[str] = []
    resolved = resolve_tool(name, known_tools, protect=protect)
    if resolved and resolved != name:
        notes.append("tool %s→%s" % (name, resolved))
        name = resolved
    if not resolved:
        return name, args, notes      # unknown — let the caller report it

    params = schema_for(name) or {}
    props = params.get("properties") or {}
    required = params.get("required") or []
    if isinstance(args, dict):
        args, arg_notes = repair_args(args, props, required)
        notes += arg_notes
    return name, args, notes
