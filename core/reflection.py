"""Reflection engine — Yasumi's self-correction and mistake-learning layer.

Three jobs, all built around one observable truth: `executed`, the list of
tools that ACTUALLY ran this turn. A small local model narrates convincingly,
so words are never trusted over the tool ledger.

1. verify()   — post-turn check: did the reply claim/require an action that
                never ran? Returns a Correction (a nudge + how many tool
                rounds to grant) for ONE corrective pass. Generalizes the old
                hand-coded _DOC/_FILE/_MAIL/_MSG narration guards into a
                data-driven rule table, and adds intent-agnostic detectors:
                code-written-in-chat-as-if-executed, success-claimed-with-no-
                action-tool, and success-claimed-over-a-failed-tool-result.
2. lessons    — every confirmed failure is distilled into one imperative
                lesson and stored (SQLite + embedding). preface() recalls
                relevant lessons BEFORE the next similar request so the same
                mistake is pre-empted, not re-corrected. This is the
                persistent "understands what it made wrong" memory.
3. user_correction() — when the user says "that's wrong / you didn't actually
                do it / fix it", builds a corrective context for the PREVIOUS
                turn and triggers lesson extraction for it.

An optional NarrationClassifier (a tiny MLP over Ollama embeddings, built on
core.deep_learning.DeepNeuralEngine) provides an ADVISORY narration-risk
score for replies no deterministic rule matched. It never overrides the
deterministic table — on a 7B, false corrective rounds are worse than an
occasional miss.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Pattern, Tuple

try:
    import numpy as np
except ImportError:          # degrade: semantic recall + classifier off
    np = None  # type: ignore


# a tool result that is actually a failure, by this codebase's own wording
# conventions (tools.py error strings + respond()'s denial strings)
FAILURE_LEXICON = re.compile(
    r"^(?:couldn't|could not|failed|cannot|can't|error\b)"
    r"|\b(?:failed to|no results? found|search execution failed|"
    r"unknown tool|missing required argument|invalid arguments|"
    r"that capability is disabled|the user denied|was not carried out|"
    r"timed? ?out|not installed|not found on this mac)\b", re.I)

# the reply asserts a concrete action happened
SUCCESS_CLAIM = re.compile(
    r"\bI(?:'ve| have| just)? (?:opened|created|sent|saved|wrote|written|"
    r"made|launched|started|played|searched|found|set|turned|enabled|"
    r"disabled|downloaded|installed|scheduled|composed|drafted)\b"
    r"|\byou can (?:explore|find|see|view) (?:the|it|them)\b"
    r"|\b(?:is|are) now (?:open|playing|running|set|enabled|disabled)\b"
    # INDIRECT / PASSIVE claims — a small model often reports success without
    # ever saying "I". "The email is on its way" asserts the action just as
    # strongly as "I sent it", and was slipping past the guard.
    r"|\b(?:is|are) on (?:its|their) way\b"
    r"|\b(?:has|have) been (?:sent|saved|created|opened|written|posted|"
    r"scheduled|delivered|added|updated)\b"
    r"|\b(?:sent|saved|created|opened|written|posted|done|completed)"
    r"\s*(?:it|that|this)?\s*[!.]"
    r"|\ball (?:set|done)\b|\bthat's (?:sent|saved|done)\b",
    re.I)

# code presented in chat that reads like it was meant to DO something
CODE_IN_CHAT = re.compile(
    r"```|~~~"
    r"|\bwebbrowser\.open\s*\("
    r"|\brequests\.(?:get|post)\s*\("
    r"|\burllib\.request\b"
    r"|\bsubprocess\.(?:run|Popen|call)\s*\("
    r"|\bos\.system\s*\("
    r"|\bosascript\s+-e\b")

# the user is telling us the previous turn was wrong
USER_CORRECTION = re.compile(
    r"\b(?:that(?:'s| is| was)? (?:wrong|incorrect|not right|not what)|"
    r"you (?:didn'?t|did not|never) (?:actually )?(?:do|open|send|create|"
    r"run|execute|make|write) (?:it|that|anything)|"
    r"it (?:didn'?t|did not|doesn'?t) (?:work|happen|open|run)|"
    r"nothing (?:happened|opened|ran)|"
    r"you (?:just|only) (?:described|narrated|wrote code|showed code|"
    r"talked about) |"
    r"(?:actually|really) (?:do|run|execute|open) it\b|"
    r"do it for real|"
    r"fix (?:your|that|this) (?:mistake|error|answer)|"
    r"correct (?:yourself|your (?:mistake|answer|error))|"
    r"(?:learn from|understand) (?:your|that|this) mistake|"
    r"try (?:that |it )?again(?:,? (?:but )?properly| correctly)?)\b", re.I)

# tools that RETURN content (their result is data, not a status line) — a
# failure-word inside their output is part of the content, not the tool
# failing, so they are exempt from the false-success check
_CONTENT_TOOLS = frozenset({
    "read_file", "read_webpage", "web_search", "answer_online", "get_news",
    "get_stock", "search_chat_history", "list_folder", "system_stats",
    "device_info", "read_system_logs", "cyber_analyst",
})

# tools whose execution means "an action really happened"
ACTION_TOOLS = frozenset({
    "open_app", "quit_app", "open_url", "open_in_chrome", "open_path",
    "run_shell", "run_python", "run_powershell", "run_applescript",
    "run_cpp", "write_file", "create_document", "compose_email",
    "send_message", "answer_online", "web_search", "read_webpage",
    "take_screenshot", "set_volume", "media_control", "set_system_setting",
    "sleep_display", "speak", "play_media", "read_file", "list_folder",
    "instagram_dm", "play_youtube", "play_spotify",
})


@dataclass(frozen=True)
class VerifyRule:
    """One narration-guard rule: intent pattern → required evidence."""
    name: str
    intent: Pattern
    nudge: str
    rounds: int = 2
    requires_tool: Optional[str] = None
    requires_any: Tuple[str, ...] = ()
    requires_text: Optional[Pattern] = None
    suppressed_by: Optional[Pattern] = None

    def unmet(self, user_text: str, executed: List[str], reply: str,
              search: Callable[[Pattern, str], bool]) -> bool:
        if not search(self.intent, user_text):
            return False
        if self.suppressed_by is not None and search(self.suppressed_by,
                                                     user_text):
            return False
        if self.requires_any:
            return not any(t in executed for t in self.requires_any)
        if self.requires_tool is not None:
            return self.requires_tool not in executed
        if self.requires_text is not None:
            return not self.requires_text.search(reply)
        return False


@dataclass
class Correction:
    rule: str
    nudge: str
    rounds: int
    missing_tool: Optional[str] = None
    diagnosis: str = ""


def _plain_search(pattern: Pattern, text: str) -> bool:
    return bool(pattern.search(text))


class ReflectionStore:
    """SQLite-backed store of distilled lessons from confirmed mistakes.

    Same durability conventions as ngram_store: WAL, synchronous=NORMAL,
    one connection guarded by a lock (writes come from daemon threads).
    """

    def __init__(self, db_path: str, llm=None) -> None:
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS lessons ("
            " id INTEGER PRIMARY KEY,"
            " rule TEXT NOT NULL,"
            " signature TEXT NOT NULL,"
            " request TEXT NOT NULL,"
            " missing_tool TEXT,"
            " lesson TEXT NOT NULL,"
            " embedding BLOB,"
            " hits INTEGER DEFAULT 1,"
            " resolved INTEGER DEFAULT 0,"
            " created REAL, last_seen REAL,"
            " UNIQUE(rule, signature))")
        self._db.execute("CREATE INDEX IF NOT EXISTS idx_lessons_rule"
                         " ON lessons(rule)")
        self._db.commit()
        self.llm = llm

    @staticmethod
    def _signature(request: str) -> str:
        words = re.findall(r"[a-z0-9]+", (request or "").lower())
        return " ".join(words)[:200]

    def _embed(self, text: str) -> Optional[bytes]:
        if self.llm is None or np is None:
            return None
        try:
            vec = self.llm.embed(text[:800])
            if not vec:
                return None
            return np.asarray(vec, dtype=np.float32).tobytes()
        except Exception:
            return None

    def record(self, rule: str, request: str, missing_tool: Optional[str],
               lesson: str, resolved: bool) -> None:
        sig = self._signature(request)
        emb = self._embed(request)
        now = time.time()
        with self._lock:
            self._db.execute(
                "INSERT INTO lessons (rule, signature, request, missing_tool,"
                " lesson, embedding, resolved, created, last_seen)"
                " VALUES (?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(rule, signature) DO UPDATE SET"
                " hits = hits + 1, last_seen = excluded.last_seen,"
                " lesson = excluded.lesson, resolved = excluded.resolved",
                (rule, sig, request[:500], missing_tool, lesson[:500],
                 emb, int(resolved), now, now))
            self._db.commit()

    def prune_stale(self, days: int = 60) -> int:
        cutoff = time.time() - days * 86400
        with self._lock:
            cur = self._db.execute(
                "DELETE FROM lessons WHERE resolved=1 AND hits<=1"
                " AND last_seen < ?", (cutoff,))
            self._db.commit()
            return cur.rowcount

    def recall_for_rules(self, rule_names: List[str], k: int = 2
                         ) -> List[str]:
        """Deterministic recall: lessons for the given rule kinds, most
        recurrent first. Sub-millisecond, no embeddings involved."""
        if not rule_names:
            return []
        marks = ",".join("?" for _ in rule_names)
        with self._lock:
            rows = self._db.execute(
                "SELECT lesson FROM lessons WHERE rule IN (%s)"
                " ORDER BY hits DESC, last_seen DESC LIMIT ?" % marks,
                (*rule_names, k)).fetchall()
        return [r[0] for r in rows]

    def recall_semantic(self, request: str, k: int = 2,
                        min_sim: float = 0.60) -> List[str]:
        """Embedding recall for free-form requests similar to past failures."""
        if self.llm is None or np is None:
            return []
        try:
            qv = self.llm.embed(request[:800])
        except Exception:
            return []
        if not qv:
            return []
        q = np.asarray(qv, dtype=np.float32)
        qn = float(np.linalg.norm(q))
        if qn <= 0.0:
            return []
        with self._lock:
            rows = self._db.execute(
                "SELECT lesson, embedding FROM lessons"
                " WHERE embedding IS NOT NULL").fetchall()
        scored: List[Tuple[float, str]] = []
        for lesson, blob in rows:
            v = np.frombuffer(blob, dtype=np.float32)
            if v.shape != q.shape:
                continue
            vn = float(np.linalg.norm(v))
            if vn <= 0.0:
                continue
            sim = float(np.dot(q, v) / (qn * vn))
            if sim >= min_sim:
                scored.append((sim, lesson))
        scored.sort(reverse=True)
        return [l for _, l in scored[:k]]

    def sample(self, limit: int = 200) -> List[Tuple[str, str]]:
        """(request, rule) rows for classifier training."""
        with self._lock:
            return self._db.execute(
                "SELECT request, rule FROM lessons"
                " ORDER BY last_seen DESC LIMIT ?", (limit,)).fetchall()

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            total = self._db.execute(
                "SELECT COUNT(*) FROM lessons").fetchone()[0]
            resolved = self._db.execute(
                "SELECT COUNT(*) FROM lessons WHERE resolved=1").fetchone()[0]
            by_rule = dict(self._db.execute(
                "SELECT rule, COUNT(*) FROM lessons GROUP BY rule").fetchall())
        return {"lessons": total, "resolved": resolved, "by_rule": by_rule}

    def close(self) -> None:
        with self._lock:
            try:
                self._db.commit()
                self._db.close()
            except Exception:
                pass


class NarrationClassifier:
    """Learns to score "this reply narrates an action that never happened".

    Trains a 2-layer MLP (core.deep_learning.DeepNeuralEngine) on embedding
    vectors: positives are requests that led to recorded failures, negatives
    are sampled clean exchanges. Purely advisory — a score, never a veto.
    """

    def __init__(self, llm, store: ReflectionStore,
                 weights_path: str) -> None:
        self.llm = llm
        self.store = store
        self.weights_path = weights_path
        self._net = None
        self._dim = 0
        self._lock = threading.Lock()
        self._load()

    def _build(self, dim: int):
        from core.deep_learning import DeepNeuralEngine, DenseLayer, ReLU, Sigmoid
        net = DeepNeuralEngine()
        net.add_layer(DenseLayer(dim, 32))
        net.add_layer(ReLU())
        net.add_layer(DenseLayer(32, 1))
        net.add_layer(Sigmoid())
        return net

    def _load(self) -> None:
        if np is None or not os.path.exists(self.weights_path):
            return
        try:
            data = np.load(self.weights_path)
            dim = int(data["w0"].shape[0])
            net = self._build(dim)
            net.layers[0].weights = data["w0"]
            net.layers[0].biases = data["b0"]
            net.layers[2].weights = data["w1"]
            net.layers[2].biases = data["b1"]
            self._net, self._dim = net, dim
        except Exception:
            self._net = None

    def _save(self) -> None:
        if self._net is None or np is None:
            return
        try:
            np.savez(self.weights_path,
                     w0=self._net.layers[0].weights,
                     b0=self._net.layers[0].biases,
                     w1=self._net.layers[2].weights,
                     b1=self._net.layers[2].biases)
        except Exception:
            pass

    def predict_risk(self, text: str) -> float:
        """0..1 narration-risk for a user request; 0.0 when untrained."""
        if self._net is None or np is None:
            return 0.0
        try:
            vec = self.llm.embed(text[:800])
            if not vec or len(vec) != self._dim:
                return 0.0
            x = np.asarray([vec], dtype=np.float64)
            with self._lock:
                out = self._net.forward(x)
            return float(out[0][0])
        except Exception:
            return 0.0

    def train(self, negatives: List[str], min_positives: int = 12) -> bool:
        """Train on stored failure requests (label 1) vs clean ones (0).
        Returns True if a model was (re)trained and saved."""
        if np is None:
            return False
        positives = [req for req, _ in self.store.sample(200)]
        if len(positives) < min_positives or len(negatives) < min_positives:
            return False
        xs, ys = [], []
        for text, label in ([(p, 1.0) for p in positives]
                            + [(n, 0.0) for n in negatives]):
            try:
                v = self.llm.embed(text[:800])
            except Exception:
                continue
            if v:
                xs.append(v)
                ys.append([label])
        if len(xs) < min_positives * 2:
            return False
        dim = len(xs[0])
        xs = [v for v in xs if len(v) == dim]
        x = np.asarray(xs, dtype=np.float64)
        y = np.asarray(ys[:len(xs)], dtype=np.float64)
        with self._lock:
            self._net = self._build(dim)
            self._dim = dim
            self._net.train(x, y, epochs=200, learning_rate=0.05)
        self._save()
        return True


_CODE_NUDGE = (
    "SYSTEM CHECK: your reply contained code but nothing was executed — "
    "writing code in a chat message does NOT run it. If the task needs "
    "code to run, call run_python or run_shell with it. If the task was "
    "to look something up or open something, call the matching tool "
    "(answer_online, open_in_chrome, open_url) instead. Redo the task "
    "with real tool calls NOW; only show code as text when the user asked "
    "to SEE code.")

_CLAIM_NUDGE = (
    "SYSTEM CHECK: your reply claims an action was completed, but no "
    "action tool was executed this turn — the claim is false. Nothing "
    "was opened, sent, created or searched. Perform the task for real "
    "NOW using your tools, then report only what the tool results show.")

_FALSE_SUCCESS_NUDGE = (
    "SYSTEM CHECK: a tool you called FAILED (its result above reports an "
    "error), yet your reply claims success. Retry the task now: fix the "
    "arguments or use a different tool. If it still fails, tell the user "
    "plainly that it failed and why — never claim success over a failure.")

_LESSON_PREFACE = (
    "LESSONS FROM YOUR OWN PAST MISTAKES — these corrections were learned "
    "from earlier failures on similar requests; follow them:\n- %s")

_CORRECTION_PREFACE = (
    "SELF-CORRECTION CONTEXT: the user says your previous reply was wrong "
    "or that you claimed an action you never performed. Previous request: "
    "\"%s\". Your previous reply (may contain the mistake): \"%s\". Tools "
    "that actually ran: %s. Diagnose the gap, then REDO the task correctly "
    "using real tool calls — do not apologize at length, just fix it.")

_LESSON_PROMPT = (
    "A local AI assistant made a mistake. Given the user's request, what "
    "went wrong, and the tool it should have used, write ONE short "
    "imperative lesson (max 25 words) the assistant should follow next "
    "time. Refer to tools by their exact names. Output only the lesson "
    "sentence — no preamble, and never invent names, apps or facts that "
    "are not in the input.")


class ReflectionEngine:
    MAX_PASSES = 3          # absolute ceiling on corrective rounds per turn;
    # the power mode picks the actual count below this (low 1 … max 3)
    NN_THRESHOLD = 0.85     # advisory classifier must be very sure

    def __init__(self, llm, store: ReflectionStore,
                 rules: Optional[List[VerifyRule]] = None,
                 search: Callable[[Pattern, str], bool] = _plain_search,
                 classifier: Optional[NarrationClassifier] = None) -> None:
        self.llm = llm
        self.store = store
        self.rules = rules or []
        self.search = search
        self.classifier = classifier

    def preface(self, user_text: str) -> Optional[str]:
        """Lessons to inject before answering a request that resembles a
        past failure. Deterministic rule match first, then semantic."""
        try:
            matched = [r.name for r in self.rules
                       if self.search(r.intent, user_text)]
            lessons = self.store.recall_for_rules(matched, k=2)
            if len(lessons) < 2:
                for l in self.store.recall_semantic(user_text, k=2):
                    if l not in lessons:
                        lessons.append(l)
            if not lessons:
                return None
            return _LESSON_PREFACE % "\n- ".join(lessons[:3])
        except Exception:
            return None

    def user_correction(self, user_text: str,
                        last_turn: Optional[Dict[str, Any]]
                        ) -> Optional[str]:
        """If the user is correcting the previous turn, return a context
        note for the retry (and learn the lesson in the background)."""
        if not last_turn or not USER_CORRECTION.search(user_text or ""):
            return None
        prev_user = str(last_turn.get("user", ""))[:300]
        prev_reply = str(last_turn.get("reply", ""))[:400]
        executed = list(last_turn.get("executed") or [])
        self.learn_async("user_correction", prev_user, None,
                         "User rejected the reply: " + user_text[:150],
                         resolved=False)
        return _CORRECTION_PREFACE % (prev_user, prev_reply,
                                      ", ".join(executed) or "none")

    def verify(self, user_text: str, executed: List[str],
               tool_results: List[Tuple[str, str]], reply: str
               ) -> Optional[Correction]:
        """First unmet obligation, by severity. None = turn looks honest."""
        reply = reply or ""

        # Only treat short status results from non-content tools as failure signals;
        # content tools legitimately return page text containing words like "error".
        failed = [n for n, r in tool_results
                  if n not in _CONTENT_TOOLS
                  and len((r or "").strip()) <= 240
                  and FAILURE_LEXICON.search((r or "").strip())]
        if failed and SUCCESS_CLAIM.search(reply):
            return Correction("false_success", _FALSE_SUCCESS_NUDGE, 3,
                              diagnosis="claimed success over failed: "
                                        + ", ".join(failed[:3]))

        for rule in self.rules:
            if rule.unmet(user_text, executed, reply, self.search):
                return Correction(rule.name, rule.nudge, rule.rounds,
                                  missing_tool=rule.requires_tool,
                                  diagnosis="required evidence missing")

        acted = any(t in ACTION_TOOLS for t in executed)
        wants_action = self._wants_action(user_text)
        if (wants_action and not acted and CODE_IN_CHAT.search(reply)
                and SUCCESS_CLAIM.search(reply)):
            return Correction("code_in_chat", _CODE_NUDGE, 3,
                              diagnosis="code fences + success claim, "
                                        "no action tool ran")

        if wants_action and not acted and SUCCESS_CLAIM.search(reply):
            return Correction("claim_without_action", _CLAIM_NUDGE, 3,
                              diagnosis="success claim, no action tool ran")

        if (self.classifier is not None and wants_action and not acted
                and self.classifier.predict_risk(user_text)
                >= self.NN_THRESHOLD):
            return Correction("nn_suspected_narration", _CLAIM_NUDGE, 2,
                              diagnosis="classifier risk >= %.2f"
                                        % self.NN_THRESHOLD)
        return None

    @staticmethod
    def _wants_action(user_text: str) -> bool:
        from core import neural as neural_mod
        return bool(neural_mod._ACTION_VERBS.search(user_text or ""))

    def learn_async(self, rule: str, request: str,
                    missing_tool: Optional[str], what_went_wrong: str,
                    resolved: bool) -> None:
        """Distill + persist a lesson in the background (never blocks)."""

        def worker() -> None:
            lesson = self._distill(request, what_went_wrong, missing_tool)
            try:
                self.store.record(rule, request, missing_tool, lesson,
                                  resolved)
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _distill(self, request: str, what_went_wrong: str,
                 missing_tool: Optional[str]) -> str:
        """One imperative lesson sentence; template fallback if LLM fails."""
        fallback = ("For requests like '%s': %s%s." % (
            request[:120], what_went_wrong[:150],
            (" — call %s" % missing_tool) if missing_tool else ""))
        if self.llm is None:
            return fallback
        try:
            out = self.llm.complete(
                [{"role": "system", "content": _LESSON_PROMPT},
                 {"role": "user", "content": json.dumps({
                     "request": request[:300],
                     "what_went_wrong": what_went_wrong[:300],
                     "should_have_used": missing_tool or "a real tool call",
                 })}],
                temperature=0.1) or ""
            out = out.strip().strip('"')
            # a usable lesson is one short sentence, not a rambling apology
            if 10 <= len(out) <= 220 and "\n" not in out:
                return out
        except Exception:
            pass
        return fallback

    def stats(self) -> Dict[str, Any]:
        s = self.store.stats()
        s["classifier_trained"] = bool(self.classifier
                                       and self.classifier._net is not None)
        s["rules"] = [r.name for r in self.rules]
        return s
