"""Multi-step exact solving — the model plans, the CAS computes.

A hard problem ("a train leaves at 40 km/h, another at 55 two hours later,
when does it catch up, and what's that as a percentage of the trip") fails
today in one of two ways: the 7B does the arithmetic itself and gets it
subtly wrong, or `calculate` is handed one expression that can't express the
whole chain.

This splits the labour along the line each side is actually good at:

    the model  → turns words into NAMED EXPRESSIONS, and nothing else.
                 It never reports a numeric answer; it is not trusted to.
    mathkit    → evaluates every expression exactly (AST + sympy), with
                 earlier results substituted into later steps.

The consequence is the useful one: an arithmetic slip becomes impossible,
because no number in the final answer was produced by the language model.
If a step won't evaluate, that step is reported as failed rather than
papered over.

BACK-LEARNING: a chain that solves cleanly is stored, keyed by the shape of
the problem, and recalled to seed the plan for similar problems later — so
the same class of question gets faster and steadier with use.

    solve(problem, llm)  -> Solution
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from core import mathkit

_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MAX_STEPS = 12


@dataclass
class Step:
    name: str
    expr: str
    why: str = ""
    value: Optional[str] = None
    ok: bool = False
    error: str = ""


@dataclass
class Solution:
    ok: bool = False
    problem: str = ""
    steps: List[Step] = field(default_factory=list)
    answer: str = ""
    failed_at: Optional[str] = None
    recalled: bool = False
    note: str = ""

    def render(self) -> str:
        if not self.steps:
            return self.note or "I couldn't turn that into calculable steps."
        out = []
        for s in self.steps:
            if s.ok:
                out.append("  %s = %s%s" % (s.name, s.value,
                                            ("   (%s)" % s.why) if s.why else ""))
            else:
                out.append("  %s — could not compute: %s" % (s.name, s.error))
        head = ("Solved in %d exact steps:" % len(self.steps)) if self.ok else \
               ("Got %d step(s) in, then hit a problem:"
                % sum(1 for s in self.steps if s.ok))
        tail = ("\nAnswer: %s" % self.answer) if self.ok else ""
        if self.recalled:
            tail += "\n(Plan seeded from a similar problem solved before.)"
        return head + "\n" + "\n".join(out) + tail


_PLAN_SYS = """You convert a problem into ORDERED, NAMED ARITHMETIC STEPS.

Rules — these are absolute:
- Output ONLY a JSON array. No prose, no markdown.
- Each element: {"name": "<identifier>", "expr": "<expression>", "why": "<short reason>"}
- `expr` must be a MATHEMATICAL EXPRESSION ONLY: numbers, + - * / ** ( ), %%,
  sqrt(), sin(), log(), and the NAMES of earlier steps.
- NEVER put the answer in `expr`. NEVER compute anything yourself.
- The LAST step is the final answer.
- Use at most %d steps. If the problem needs no arithmetic, return [].

Example — "15%% tip on a 240 bill split 3 ways":
[{"name":"tip","expr":"240 * 0.15","why":"the tip"},
 {"name":"total","expr":"240 + tip","why":"bill plus tip"},
 {"name":"each","expr":"total / 3","why":"split three ways"}]
""" % _MAX_STEPS


def _parse_plan(raw: str) -> List[Step]:
    if not raw:
        return []
    txt = raw.strip()
    a, b = txt.find("["), txt.rfind("]")
    if a == -1 or b <= a:
        return []
    try:
        data = json.loads(txt[a:b + 1])
    except Exception:
        return []
    steps: List[Step] = []
    for item in data[:_MAX_STEPS]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        expr = str(item.get("expr") or "").strip()
        if not _NAME.match(name) or not expr:
            continue
        steps.append(Step(name=name, expr=expr,
                          why=str(item.get("why") or "").strip()[:80]))
    return steps


def _substitute(expr: str, bound: Dict[str, str]) -> str:
    """Replace earlier step names with their computed values.

    Longest name first so `total` isn't clobbered inside `total_tax`, and
    word-boundary anchored so it never edits a substring of a function name.
    """
    out = expr
    for name in sorted(bound, key=len, reverse=True):
        out = re.sub(r"\b%s\b" % re.escape(name), "(%s)" % bound[name], out)
    return out


def _numeric(result: str) -> Optional[str]:
    """mathkit returns 'expr = value'; keep the value side."""
    if "=" not in result:
        return None
    val = result.rsplit("=", 1)[1].strip()
    return val or None


def solve(problem: str, llm: Any = None) -> Solution:
    """Plan with the model, compute with the CAS, return the exact chain."""
    sol = Solution(problem=(problem or "").strip())
    if not sol.problem:
        return sol

    plan_text = ""
    exact, hint = _recall(sol.problem)
    if exact:
        # identical problem — the stored plan's numbers are still correct
        plan_text = exact
        sol.recalled = True
    elif llm is not None:
        try:
            sys_prompt = _PLAN_SYS
            if hint:
                # A plan for a same-SHAPE problem is shown as an EXAMPLE only.
                # It must never be executed directly: its numbers belong to
                # the old problem, so reusing it verbatim would compute a
                # confident, wrong answer for this one.
                sys_prompt += ("\n\nA similar problem was solved with this "
                               "shape of plan. Follow its STRUCTURE but use "
                               "THIS problem's numbers:\n" + hint[:600])
                sol.recalled = True
            plan_text = llm.complete(
                [{"role": "system", "content": sys_prompt},
                 {"role": "user", "content": sol.problem}],
                temperature=0.0)
        except Exception as exc:
            sol.note = "Couldn't plan the steps: %s" % exc
            return sol
    else:
        sol.note = "No planner available."
        return sol

    steps = _parse_plan(plan_text)
    if not steps:
        sol.note = ("That doesn't decompose into arithmetic steps — "
                    "answering it directly instead.")
        return sol

    bound: Dict[str, str] = {}
    for st in steps:
        concrete = _substitute(st.expr, bound)
        result = mathkit.evaluate(concrete)
        val = _numeric(result)
        if val is None or result.startswith("Can't calculate"):
            st.ok = False
            st.error = result[:120]
            sol.steps.append(st)
            sol.failed_at = st.name
            sol.ok = False
            return sol
        st.ok, st.value = True, val
        bound[st.name] = val
        sol.steps.append(st)

    sol.ok = True
    sol.answer = sol.steps[-1].value or ""
    if not sol.recalled:
        _remember(sol.problem, plan_text)
    return sol


_DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "data", "solver.db")
_STOP = frozenset("a an the is are was of in on at to for from by with and or "
                  "what how much many if then that this it".split())


def _signature(problem: str) -> str:
    """Shape of the problem, numbers removed — '15% tip on 240' and
    '20% tip on 90' share a signature, so one teaches the other."""
    t = re.sub(r"\d+(?:\.\d+)?", "#", (problem or "").lower())
    words = [w for w in re.findall(r"[a-z#%]+", t) if w not in _STOP]
    return " ".join(sorted(set(words)))[:300]


def _conn():
    os.makedirs(os.path.dirname(_DB), exist_ok=True)
    c = sqlite3.connect(_DB, timeout=3)
    c.execute("CREATE TABLE IF NOT EXISTS plans("
              "sig TEXT PRIMARY KEY, plan TEXT, problem TEXT,"
              " hits INTEGER DEFAULT 0, ts REAL)")
    return c


def _remember(problem: str, plan: str) -> None:
    try:
        with _conn() as c:
            c.execute("INSERT OR REPLACE INTO plans(sig,plan,problem,hits,ts)"
                      " VALUES(?,?,?,COALESCE((SELECT hits FROM plans WHERE "
                      "sig=?),0),?)",
                      (_signature(problem), plan, problem,
                       _signature(problem), time.time()))
    except Exception:
        pass


def _recall(problem: str):
    """(exact_plan, shape_hint).

    `exact_plan` is only returned for a character-identical problem, where
    the stored numbers are still the right ones and the plan can be executed
    as-is. For a same-SHAPE problem we return the plan as a HINT instead —
    it seeds the structure while the planner re-derives the numbers. Handing
    back a shape-match to execute would substitute the OLD problem's values
    and produce a confidently wrong answer.
    """
    try:
        with _conn() as c:
            row = c.execute("SELECT plan, problem FROM plans WHERE sig=?",
                            (_signature(problem),)).fetchone()
            if row:
                c.execute("UPDATE plans SET hits=hits+1 WHERE sig=?",
                          (_signature(problem),))
                if (row[1] or "").strip() == (problem or "").strip():
                    return row[0], None
                return None, row[0]
    except Exception:
        pass
    return None, None


def stats() -> Dict[str, Any]:
    try:
        with _conn() as c:
            n, h = c.execute("SELECT COUNT(*), COALESCE(SUM(hits),0) "
                             "FROM plans").fetchone()
        return {"plans_learned": n, "times_reused": h}
    except Exception:
        return {"plans_learned": 0, "times_reused": 0}
