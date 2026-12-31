"""Yasumi's neural engine — the layer that learns, predicts and deliberates.

Three faculties, all fully on-device, all gated by `neural.power` in
config.yaml (off / low / balanced / max — editable live from the Config
modal):

  1. LEARN    — every user message updates a word-level n-gram model
                (unigram/bigram/trigram counts, persisted to
                data/neural/model.json). Bootstraps from the entire
                existing chat history on startup, then learns online.
  2. PREDICT  — completes what the user is typing before they finish:
                finishes the current half-typed word, then extends with
                the most likely next words. Pure counting — microsecond
                lookups, no LLM call, so it can run on every keystroke.
  3. DELIBERATE — for genuinely complex requests, runs one fast hidden
                planning pass through the LLM (llm.complete) that breaks
                the request into concrete tool-steps, and hands the plan
                to the main reply loop. This is a plan-first reasoning
                layer, NOT a bigger model: a 7B cannot be made to think
                like a frontier model, but it follows its own written
                plan far more reliably than it improvises.

Nothing here raises: a corrupt model file, a failed save, or an
unreachable LLM all degrade to "no prediction / no plan", never to a
broken chat.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional

from core.ngram_store import NGramStore

_WORD_RE = re.compile(r"[A-Za-z0-9'’-]+")

# power modes (low/medium/high/max) and everything they scale — runtime AND
# reasoning depth — now live in core/power.py, the single source of truth.

_MAX_UNIGRAMS = 30000
_MAX_BIGRAMS = 60000
_MAX_TRIGRAMS = 80000
_MIN_COUNT_TO_PREDICT = 2      # never suggest something seen only once
_MAX_LEARN_TOKENS = 500        # per message


def _tokens(text: str) -> List[str]:
    return [t.lower() for t in _WORD_RE.findall(text or "")]


class Predictor:
    """Word-level n-gram completion model, backed by SQLite (WAL).

    Same public surface as before (learn / predict / save / stats) but the
    counts live in an indexed on-disk DB via NGramStore instead of a flat
    JSON blob — incremental writes, sub-ms lookups, no full-file rewrite.
    """

    def __init__(self, path: str) -> None:
        # `path` is the legacy model.json location; the DB lives beside it
        # and we migrate that JSON in once if present.
        self.path = path
        db_path = os.path.join(os.path.dirname(path) or ".", "ngrams.db")
        self.store = NGramStore(db_path)
        try:
            self.store.migrate_from_json(path)
        except Exception:
            pass

    @property
    def learned_messages(self) -> int:
        return self.store.learned_messages()

    def stats(self) -> Dict[str, int]:
        vocab, patterns = self.store.counts()
        return {"vocabulary": vocab, "patterns": patterns,
                "learned_messages": self.store.learned_messages()}

    def save(self) -> None:
        # SQLite persists incrementally on every learn(); nothing to flush.
        # Kept for API compatibility with the old JSON predictor.
        pass

    def prune_stale(self, days: int = 7) -> int:
        return self.store.prune_stale(days)

    def learn(self, text: str, save: bool = True) -> None:
        toks = _tokens(text)[:_MAX_LEARN_TOKENS]
        if toks:
            self.store.learn_tokens(toks)

    def _next_word(self, context: List[str]) -> Optional[str]:
        """Most likely next word after `context` (last 2 tokens), or None."""
        best_word, best_score = None, 0
        if len(context) >= 2:
            for w, count in self.store.trigram_continuations(
                    context[-2], context[-1]).items():
                if count >= _MIN_COUNT_TO_PREDICT and count * 25 > best_score:
                    best_word, best_score = w, count * 25
        if context:
            for w, count in self.store.bigram_continuations(
                    context[-1]).items():
                if count >= _MIN_COUNT_TO_PREDICT and count * 5 > best_score:
                    best_word, best_score = w, count * 5
        return best_word

    def _complete_word(self, partial: str, context: List[str]) -> Optional[str]:
        """Finish a half-typed word, biased by the words just before it."""
        if len(partial) < 2:
            return None
        bi_ctx = (self.store.bigram_continuations(context[-1])
                  if context else {})
        tri_ctx = (self.store.trigram_continuations(context[-2], context[-1])
                   if len(context) >= 2 else {})
        best_word, best_score = None, 0
        for word, count in self.store.unigram_prefix(partial):
            if count < _MIN_COUNT_TO_PREDICT or len(word) <= len(partial):
                continue
            score = count + 5 * bi_ctx.get(word, 0) + 25 * tri_ctx.get(word, 0)
            if score > best_score:
                best_word, best_score = word, score
        return best_word

    def predict(self, text: str, max_words: int) -> str:
        """The greyed-out continuation for the text as typed so far."""
        if max_words <= 0 or not text or not text.strip():
            return ""
        try:
            toks = _tokens(text)
            if not toks:
                return ""
            mid_word = bool(re.search(r"[A-Za-z0-9'’-]$", text))
            out = ""
            budget = max_words
            if mid_word:
                partial = toks[-1]
                context = toks[:-1]
                full = self._complete_word(partial, context)
                if full is None:
                    return ""
                out = full[len(partial):]
                context = context + [full]
                budget -= 1
            else:
                context = list(toks)
            # Globally-optimal continuation via Dijkstra over the n-gram
            # graph (core/pathpredict.py) instead of a greedy word-at-a-time
            # walk: greedy can be trapped by a common first word that leads
            # nowhere, and measurably loses joint probability. Falls back to
            # the greedy walk if the path search yields nothing.
            words: List[str] = []
            if budget > 0:
                try:
                    from core import pathpredict
                    words = pathpredict.best_continuation(
                        self.store, context, budget)
                except Exception:
                    words = []
                if not words:
                    ctx = list(context)
                    while len(words) < budget:
                        nxt = self._next_word(ctx[-2:])
                        if nxt is None:
                            break
                        words.append(nxt)
                        ctx.append(nxt)
            for nxt in words:
                if not out and not mid_word:
                    # first predicted word after complete text: add a space
                    # only if the user hasn't already typed one
                    out = ("" if text[-1].isspace() else " ") + nxt
                else:
                    out += " " + nxt
            return out
        except Exception:
            return ""


_PLAN_PROMPT = """You are the Neural Processing Engine of Yasumi, an advanced on-device \
assistant that controls this Mac with tools (open_app, quit_app, \
run_applescript, run_shell, run_python, read_system_logs, set_system_setting, \
create_document, read_file, list_folder, open_path, open_url, web_search, \
read_webpage, calculate, get_stock, get_news, set_volume, media_control, \
take_screenshot, speak, current_time, device_info).

Break the user's request into a short numbered plan of concrete steps. For \
each step name the tool to use and what to pass it. Pay special attention to \
DATA FLOW: if a step extracts or generates data, explicitly state how it \
will be passed to the next step. If steps depend on each other, order them \
accordingly. Plans must be complete — cover every part of the request, \
including deeply system-rooted tasks. Maximum {max_steps} steps, \
one line each. Output ONLY the numbered plan, no preamble."""

_PLAN_INJECT = ("DELIBERATION PLAN — you already thought this request "
                "through in a hidden pass; this is your own plan. Execute "
                "it step by step with real tool calls, adapting if a step "
                "fails, and cover every step before replying:\n%s")

# what counts as "complex enough to deserve a planning pass"
_ACTION_VERBS = re.compile(
    r"\b(open|close|quit|create|make|write|draft|send|search|find|play|"
    r"set|change|toggle|turn|check|read|show|calculate|compute|solve|"
    r"download|install|delete|move|copy|rename|schedule|remind|tell|"
    r"ask|list|summarize|summarise|look|message|mail|email|text|call|"
    r"fill|share|enable|disable|automate|deploy|monitor|compile|parse|"
    r"analyze|analyse|process|execute)\b", re.I)
# strong connectors (each ≈ another step) vs. a bare "and"/comma that only
# hints at one when it joins two separate imperatives
_CONNECTORS = re.compile(r"\b(and then|then|after that|and also|also|"
                         r"followed by|next|finally)\b", re.I)
_WEAK_JOIN = re.compile(r"\band\b|,|;", re.I)


def _complexity(text: str) -> int:
    """0 = trivial, 1 = moderate, 2 = clearly multi-step.

    Two or more distinct action verbs is the real multi-step signal —
    "send a mail AND turn on wifi" is two jobs whether or not it uses a
    fancy connector, so a bare "and"/comma between imperatives counts."""
    t = text.strip()
    verbs = len(_ACTION_VERBS.findall(t))
    connectors = len(_CONNECTORS.findall(t))
    weak = len(_WEAK_JOIN.findall(t))
    numbered = bool(re.search(r"(?m)^\s*\d+[.)]\s", t))
    if numbered or verbs >= 3 or (verbs >= 2 and (connectors >= 1 or weak >= 1)) \
            or connectors >= 3:
        return 2
    if verbs >= 2 or (verbs >= 1 and connectors >= 1) or len(t) > 220:
        return 1
    return 0


class NeuralEngine:
    """Facade the server talks to: learn / predict / status / plan."""

    def __init__(self, config: Dict[str, Any], llm, data_dir: str) -> None:
        self.config = config     # live reference — Config saves apply here
        self.llm = llm
        self.predictor = Predictor(os.path.join(data_dir, "neural",
                                                "model.json"))
        try:
            from core.matrix_ml import MatrixIntelligence
            self.matrix_engine = MatrixIntelligence()
        except ImportError:
            self.matrix_engine = None
        # cognition graph engine — decomposes a prompt into a dependency
        # graph of capability-tagged sub-tasks (the "thinking in branches")
        try:
            from core.cognition import CognitionEngine
            self.cognition = CognitionEngine(llm)
        except Exception:
            self.cognition = None

    def _power(self) -> str:
        """The active power mode, normalized to low/medium/high/max."""
        from core import power
        try:
            return power.normalize((self.config.get("neural") or {}).get("power"))
        except Exception:
            return "high"

    def _behaviour(self) -> Dict[str, Any]:
        from core import power
        return power.behaviour(self._power())

    def _predict_enabled(self) -> bool:
        try:
            return bool((self.config.get("neural") or {})
                        .get("predict_while_typing", True))
        except Exception:
            return True

    def learn(self, text: str) -> None:
        try:
            self.predictor.learn(text)
        except Exception:
            pass

    def bootstrap_from_history(self, sessions_dir: str) -> None:
        """Train on every past user message once (startup, background)."""
        try:
            if self.predictor.learned_messages > 0:
                return  # already trained/persisted — online learning only
            names = [n for n in os.listdir(sessions_dir)
                     if n.endswith(".json")]
            for name in names:
                try:
                    with open(os.path.join(sessions_dir, name),
                              "r", encoding="utf-8") as f:
                        session = json.load(f)
                    for m in session.get("messages") or []:
                        if m.get("role") == "user" and m.get("content"):
                            self.predictor.learn(m["content"], save=False)
                except Exception:
                    continue
            self.predictor.save()
        except Exception:
            pass

    def predict(self, text: str) -> str:
        if not self._predict_enabled():
            return ""
        return self.predictor.predict(
            text, self._behaviour()["predict_words"])

    def status(self) -> Dict[str, Any]:
        from core import power
        st = self.predictor.stats()
        return {
            "power": self._power(),
            # the concrete performance this power mode implies (context size,
            # threads, tool rounds…) so the UI can show what the dial does
            "power_profile": power.summary(self._power()),
            "predict_while_typing": self._predict_enabled(),
            "vocabulary": st["vocabulary"],
            "patterns": st["patterns"],
            "learned_messages": st["learned_messages"],
        }

    def prune(self, days: int = 7) -> int:
        """Delete one-off n-grams older than `days` (background worker)."""
        try:
            return self.predictor.prune_stale(days)
        except Exception:
            return 0

    def plan_for(self, user_text: str) -> Optional[str]:
        """A plan-injection message for complex requests, else None.

        The threshold scales with power: low never plans (fast/shallow);
        medium/high plan clearly multi-step requests (complexity ≥ 2); max
        plans moderate ones too (≥ 1) and plans deeper.
        """
        b = self._behaviour()
        need = b["plan_min_complexity"]
        if _complexity(user_text) < need:
            return None
        # cognition graph first (only when this power mode enables it): a
        # dependency-aware plan naming each tool + what it waits on. Falls back
        # to the flat numbered plan otherwise.
        if b.get("cognition") and self.cognition is not None:
            try:
                graph = self.cognition.process(user_text)
                if len(graph.nodes) >= 2:
                    return graph.plan_injection()[:1400]
            except Exception:
                pass
        max_steps = 10 if self._power() == "max" else 6
        try:
            # cap generation: this hidden plan is composed BEFORE the user's
            # real answer starts streaming, so every token here is pure
            # up-front latency. A numbered plan of a few steps fits easily.
            plan = self.llm.complete(
                [{"role": "system",
                  "content": _PLAN_PROMPT.format(max_steps=max_steps)},
                 {"role": "user", "content": user_text}],
                temperature=0.15, num_predict=256)
        except Exception:
            return None
        plan = (plan or "").strip()
        if not plan or not re.search(r"(?m)^\s*1[.)]", plan):
            return None   # didn't come back as a usable numbered plan
        return _PLAN_INJECT % plan[:1200]

    def think(self, user_text: str) -> Optional[str]:
        """Render BOTH the recursive intent breakdown (to the tiniest intent)
        and the execution graph (tools + dependencies) for a prompt — used by
        the `think` tool so the user can see how a request is understood."""
        if self.cognition is None:
            return None
        parts: List[str] = []
        try:
            from core.semantics import understand, render_understanding
            parts.append(render_understanding(understand(user_text)))
        except Exception:
            pass
        try:
            from core.cognition import deep_segment, render_intents
            parts.append(render_intents(deep_segment(user_text)))
        except Exception:
            pass
        try:
            parts.append(self.cognition.process(user_text).render_tree())
        except Exception:
            pass
        return "\n\n".join(parts) if parts else None
