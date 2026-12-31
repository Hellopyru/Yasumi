"""Knowledge Core — Yasumi's "understood-correct-answers" memory.

Distinct from the other two memories:
  • core/memory.py     stores FACTS ABOUT THE USER (preferences, routines).
  • core/reflection.py stores LESSONS FROM MISTAKES (what went wrong).
  • THIS stores UNDERSTOOD CORRECT ANSWERS — when a question was answered well,
    the (prompt → answer) pair is kept so the SAME (or a very close) question
    later is recalled instantly instead of recomputed. That is what lets the
    assistant "build on itself": every confirmed answer strengthens the base.

Design:
  recall(prompt)  — embed the prompt, find the closest stored answer above a
                    HIGH similarity floor (only reuse when it is really the
                    same question), reinforce it (hits++/last_used), and return
                    it. Web-sourced answers go stale after a TTL: skipped when
                    online (re-fetch fresh), still served when offline.
  learn(...)      — store a new answer, or, if a near-duplicate prompt already
                    exists, reinforce it (and update the answer if it changed).
                    Confidence rises with repetition and with grounding
                    (web/tool-sourced answers start more trusted than a bare
                    model answer).

SQLite (WAL) + numpy cosine, one connection under a lock. Degrades safely:
with no embedder it simply stores/serves nothing (never raises).
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

from core import crypto

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore


# confidence a source starts at — grounded answers are trusted more
_SOURCE_CONF = {"web": 0.80, "tool": 0.72, "local": 0.55}
_CONF_MAX = 0.98
_REINFORCE_STEP = 0.05
_RECALL_SIM = 0.86        # default floor: reuse only for the same question
# A settled fact ("capital of France") does not change, so a paraphrase can be
# served from a slightly looser match. A volatile one (price, score, weather)
# must clear the strict floor AND its freshness TTL, because a near-miss there
# risks answering last week's question with last week's data.
_RECALL_SIM_STABLE = 0.80
_VOLATILE = re.compile(
    r"\b(latest|current|today|tonight|now|recent|this (?:week|month|year|"
    r"season)|price|cost|worth|stock|score|standings?|weather|forecast|"
    r"temperature|news|who won|fixtures?|results?|schedule|live|song|"
    r"music|track|spotify|playing|listening|listning)\b", re.I)
_DEDUPE_SIM = 0.93        # learn(): treat as the same stored question
_WEB_TTL_DAYS = 14        # web facts older than this are stale when online


def _is_volatile(prompt: str) -> bool:
    return bool(_VOLATILE.search(prompt or ""))


@dataclass
class KnowledgeHit:
    id: int
    prompt: str
    answer: str
    source: str
    confidence: float
    hits: int
    age_days: float
    similarity: float
    stale: bool

    def as_note(self) -> str:
        freshness = " (may be outdated — verify if it's time-sensitive)" \
            if self.stale else ""
        return ("You have answered this before and it was correct%s:\n%s"
                % (freshness, self.answer))


class KnowledgeCore:
    def __init__(self, db_path: str, llm=None,
                 web_ttl_days: int = _WEB_TTL_DAYS) -> None:
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        self.llm = llm
        self.web_ttl = web_ttl_days * 86400.0
        self._lock = threading.Lock()
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS knowledge ("
            " id INTEGER PRIMARY KEY,"
            " signature TEXT,"
            " prompt TEXT NOT NULL,"
            " answer TEXT NOT NULL,"
            " embedding BLOB,"
            " source TEXT DEFAULT 'local',"
            " confidence REAL DEFAULT 0.55,"
            " hits INTEGER DEFAULT 1,"
            " created REAL, last_used REAL)")
        self._db.execute("CREATE INDEX IF NOT EXISTS idx_know_sig"
                         " ON knowledge(signature)")
        self._db.commit()

    @staticmethod
    def _sig(prompt: str) -> str:
        return " ".join(re.findall(r"[a-z0-9]+", (prompt or "").lower()))[:200]

    def _embed(self, text: str) -> "Optional[np.ndarray]":
        if self.llm is None or np is None:
            return None
        try:
            v = self.llm.embed((text or "")[:800])
            if not v:
                return None
            arr = np.asarray(v, dtype=np.float32)
            n = float(np.linalg.norm(arr))
            return arr / n if n > 0 else None
        except Exception:
            return None

    def learn(self, prompt: str, answer: str, source: str = "local",
              confidence: Optional[float] = None) -> Optional[int]:
        """Store an understood-correct answer, or reinforce a near-duplicate.
        Returns the row id, or None if it wasn't stored."""
        prompt = (prompt or "").strip()
        answer = (answer or "").strip()
        if len(prompt) < 4 or len(answer) < 2:
            return None
        emb = self._embed(prompt)
        base_conf = confidence if confidence is not None \
            else _SOURCE_CONF.get(source, 0.55)
        now = time.time()
        sig = self._sig(prompt)
        with self._lock:
            # exact-signature or semantic duplicate → reinforce/update
            existing = self._db.execute(
                "SELECT id, answer, embedding, confidence, source"
                " FROM knowledge WHERE signature = ?", (sig,)).fetchone()
            if existing is None and emb is not None:
                found = self._best_locked(emb, _DEDUPE_SIM)
                existing = found[0] if found else None
            if existing is not None:
                rid = existing[0]
                new_conf = min(_CONF_MAX, float(existing[3]) + _REINFORCE_STEP)
                # keep the more grounded source; refresh answer + timestamp
                src = existing[4]
                if _SOURCE_CONF.get(source, 0) >= _SOURCE_CONF.get(src, 0):
                    src = source
                self._db.execute(
                    "UPDATE knowledge SET answer=?, confidence=?, hits=hits+1,"
                    " last_used=?, source=? WHERE id=?",
                    (crypto.encrypt(answer[:4000]), new_conf, now, src, rid))
                self._db.commit()
                return rid
            blob = emb.tobytes() if emb is not None else None
            cur = self._db.execute(
                "INSERT INTO knowledge (signature, prompt, answer, embedding,"
                " source, confidence, hits, created, last_used)"
                " VALUES (?,?,?,?,?,?,1,?,?)",
                (sig, prompt[:1000], crypto.encrypt(answer[:4000]), blob, source,
                 base_conf, now, now))
            self._db.commit()
            return cur.lastrowid

    def _best_locked(self, q: "np.ndarray", floor: float):
        """Return (row, similarity) for the closest entry at/above `floor`
        cosine, or None. row = (id, answer, embedding, confidence, source,
        hits, created). Caller holds the lock."""
        rows = self._db.execute(
            "SELECT id, answer, embedding, confidence, source, hits, created"
            " FROM knowledge WHERE embedding IS NOT NULL").fetchall()
        best = None
        best_sim = floor
        for r in rows:
            v = np.frombuffer(r[2], dtype=np.float32)
            if v.shape != q.shape:
                continue
            sim = float(np.dot(q, v))
            if sim >= best_sim:
                best_sim = sim
                best = (r, sim)
        return best

    def recall(self, prompt: str, online: bool = True,
               min_sim: Optional[float] = None) -> Optional[KnowledgeHit]:
        """Closest understood answer to this prompt, or None. Reinforces the
        hit (hits++/last_used) so reuse strengthens the entry.

        The similarity floor is tiered: a settled fact can be served from a
        looser paraphrase match (0.80), while anything time-sensitive keeps
        the strict floor (0.86) and is additionally subject to the web TTL."""
        if _is_volatile(prompt) and online:
            return None
        if min_sim is None:
            min_sim = _RECALL_SIM_STABLE
        emb = self._embed(prompt)
        if emb is None:
            return None
        now = time.time()
        with self._lock:
            found = self._best_locked(emb, min_sim)
            if not found:
                return None
            row, sim = found
            rid, answer, _blob, conf, source, hits, created = row
            answer = crypto.decrypt(answer)
            age_days = max(0.0, (now - float(created or now)) / 86400.0)
            stale = (source == "web" and (now - float(created or now))
                     > self.web_ttl)
            # when online, a stale web answer should be re-fetched, not reused
            if stale and online:
                return None
            self._db.execute(
                "UPDATE knowledge SET hits=hits+1, last_used=? WHERE id=?",
                (now, rid))
            self._db.commit()
        return KnowledgeHit(rid, prompt, answer, source, float(conf),
                            int(hits) + 1, age_days, sim, stale)

    def prune(self, days: int = 120, min_hits: int = 2) -> int:
        """Drop weak, unused entries (never confirmed again, gone cold)."""
        cutoff = time.time() - days * 86400
        with self._lock:
            cur = self._db.execute(
                "DELETE FROM knowledge WHERE hits < ? AND last_used < ?"
                " AND confidence < 0.75", (min_hits, cutoff))
            self._db.commit()
            return cur.rowcount

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            total = self._db.execute(
                "SELECT COUNT(*) FROM knowledge").fetchone()[0]
            by_src = dict(self._db.execute(
                "SELECT source, COUNT(*) FROM knowledge"
                " GROUP BY source").fetchall())
            avg = self._db.execute(
                "SELECT AVG(confidence) FROM knowledge").fetchone()[0]
        return {"answers": total, "by_source": by_src,
                "avg_confidence": round(avg or 0.0, 3)}

    def forget(self, rid: int) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM knowledge WHERE id=?", (rid,))
            self._db.commit()
            return cur.rowcount > 0

    def close(self) -> None:
        with self._lock:
            try:
                self._db.commit()
                self._db.close()
            except Exception:
                pass
