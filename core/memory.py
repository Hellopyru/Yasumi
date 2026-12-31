"""Yasumi's long-term memory — learns durable facts, recalls them semantically.

After every exchange the core calls ``learn()`` (in a background thread); it
asks the LLM to distil at most three durable facts about the user, embeds each
one (Ollama nomic-embed-text via ``LLMClient.embed``), dedupes against what is
already known, and appends to a single JSON file. ``recall()`` embeds a query
and returns the closest memories by cosine similarity.

Everything is deliberately light: stdlib only, plain-python cosine, one flat
JSON file with atomic writes. No public method ever raises.
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
import uuid
from typing import Any, Dict, List

from core import crypto

_EXTRACT_SYSTEM = (
    "You maintain the long-term memory of a personal AI assistant. "
    "From the exchange, extract at most 3 DURABLE facts worth remembering: "
    "(a) facts about the user — preferences, identity, projects, recurring goals; "
    "(b) behavioral routines and linguistic idiosyncrasies (e.g. niche abbreviations the user uses and what they map to, or sequences of requests they usually make together); "
    "(c) anything the user explicitly asked to remember; "
    "(d) key facts, names, or dates from research. "
    "Ignore small talk, one-off commands, and questions about what was said "
    "earlier in the chat. Each fact must be ONE SELF-CONTAINED sentence. "
    "Start user facts with \"The user\"; start world/document facts with "
    "their own subject exactly as named in the exchange. "
    "Reply with ONLY a JSON array of short strings, [] if nothing."
)

_DEDUPE_SIM = 0.92  # cosine similarity above this → considered a duplicate
_MAX_FACTS = 3
_TRUNCATE = 800


def _cosine(a: List[float], b: List[float]) -> float:
    """NumPy-accelerated cosine similarity; 0.0 on any degenerate input."""
    try:
        import numpy as np
        if not a or not b or len(a) != len(b):
            return 0.0
        vec_a, vec_b = np.array(a), np.array(b)
        na, nb = np.linalg.norm(vec_a), np.linalg.norm(vec_b)
        if na <= 0.0 or nb <= 0.0:
            return 0.0
        sim = np.dot(vec_a, vec_b) / (na * nb)
        return float(sim) if np.isfinite(sim) else 0.0
    except (TypeError, ValueError, ImportError):
        return 0.0  # degenerate stored embedding or missing numpy


class MemoryStore:
    """Persistent, embedding-indexed store of facts about the user."""

    def __init__(self, llm: Any, path: str) -> None:
        self.llm = llm
        self.path = path
        self._lock = threading.Lock()
        self._memories: List[Dict[str, Any]] = []
        try:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        except OSError:
            pass
        self._load()

    def _load(self) -> None:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                content = f.read()
            if not content:
                data = []
            else:
                data = json.loads(crypto.decrypt(content))
            if isinstance(data, list):
                self._memories = [m for m in data
                                  if isinstance(m, dict) and m.get("text")]
            else:
                self._memories = []
        except (OSError, ValueError):
            self._memories = []

    def _save(self) -> None:
        """Atomic write. Caller must hold self._lock."""
        try:
            tmp = self.path + ".tmp"
            content = crypto.encrypt(json.dumps(self._memories, ensure_ascii=False))
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(content)
            os.replace(tmp, self.path)
        except OSError:
            pass  # persistence best-effort; in-memory state stays usable

    def learn(self, user_text: str, assistant_text: str,
              session_id: str) -> int:
        """Extract durable facts from an exchange and store the new ones.

        Returns how many facts were stored (0 on any failure).
        """
        try:
            user_text = str(user_text or "")[:_TRUNCATE]
            assistant_text = str(assistant_text or "")[:_TRUNCATE]
            # cap the generation: at most a few short facts come back, so ~160
            # tokens is plenty. Uncapped, this background extraction can run for
            # 20-30s and (Ollama serves one request per model at a time) block
            # the user's very next turn behind it.
            raw = self.llm.complete([
                {"role": "system", "content": _EXTRACT_SYSTEM},
                {"role": "user",
                 "content": "User said: %s\nAssistant replied: %s"
                            % (user_text, assistant_text)},
            ], temperature=0.2, num_predict=160)
            if not raw:
                return 0

            start = raw.find("[")
            end = raw.rfind("]")
            if start == -1 or end == -1 or end <= start:
                return 0
            try:
                facts = json.loads(raw[start:end + 1])
            except ValueError:
                return 0
            if not isinstance(facts, list):
                return 0

            stored = 0
            for fact in facts:
                if stored >= _MAX_FACTS:
                    break  # cap what we store, not what junk we skip
                if not isinstance(fact, str):
                    continue
                fact = fact.strip()
                if not fact:
                    continue
                emb = self.llm.embed(fact)
                if not emb:
                    continue
                emb = [float(x) for x in emb]
                with self._lock:
                    duplicate = any(
                        _cosine(emb, m.get("embedding") or []) > _DEDUPE_SIM
                        for m in self._memories
                    )
                    if duplicate:
                        continue
                    self._memories.append({
                        "id": uuid.uuid4().hex[:12],
                        "text": fact,
                        "embedding": emb,
                        "created": float(time.time()),
                        "session_id": str(session_id or ""),
                    })
                    self._save()
                stored += 1
            return stored
        except Exception:
            return 0

    def recall(self, query: str, k: int = 6,
               min_sim: float = 0.5) -> List[str]:
        """Memories worth putting in front of the model for this query — or
        none at all.

        Selection runs through scaled dot-product attention
        (softmax(QKᵀ/√d_k)·V, see core/attention.py) rather than a plain
        cosine top-k. The difference matters: top-k ALWAYS returns its best
        rows, even when every row is irrelevant, and injecting an unrelated
        memory is how the model ends up confabulating about it. Attention
        adds two things top-k cannot express — how concentrated the match is
        (entropy) and whether the best candidate is good in absolute terms —
        and returns nothing when the answer is "nothing here fits".

        Falls back to the original cosine path if attention is unavailable.
        """
        try:
            q_emb = self.llm.embed(str(query or ""))
            if not q_emb:
                return []
            q_emb = [float(x) for x in q_emb]
            with self._lock:
                snapshot = list(self._memories)
            items = [(str(m.get("text", "")), m.get("embedding") or [])
                     for m in snapshot]
            items = [(t, e) for t, e in items if t and e]
            if not items:
                return []

            try:
                from core import attention as _attn
                sel = _attn.select_context(
                    q_emb, [e for _t, e in items], k=int(k),
                    min_similarity=float(min_sim) + 0.18)
                if sel.is_empty():
                    return []          # nothing relevant — inject nothing
                return [items[i][0] for i in sel.indices]
            except Exception:
                pass                   # fall through to the cosine path

            scored: List[Any] = []
            for text, emb in items:
                sim = _cosine(q_emb, emb)
                if sim >= float(min_sim):
                    scored.append((sim, text))
            scored.sort(key=lambda p: p[0], reverse=True)
            return [text for _sim, text in scored[:int(k)] if text]
        except Exception:
            return []

    def all(self) -> List[Dict[str, Any]]:
        """All memories without embeddings, newest first."""
        try:
            with self._lock:
                snapshot = list(self._memories)
            items = []
            # reversed → on equal timestamps the stable sort keeps the most
            # recently stored memory first.
            for m in reversed(snapshot):
                try:
                    created = float(m.get("created", 0.0) or 0.0)
                except (TypeError, ValueError):
                    created = 0.0
                if not math.isfinite(created):
                    created = 0.0  # never emit NaN/inf to JSON consumers
                items.append({
                    "id": str(m.get("id", "")),
                    "text": str(m.get("text", "")),
                    "created": created,
                    "session_id": str(m.get("session_id", "")),
                })
            items.sort(key=lambda m: m["created"], reverse=True)
            return items
        except Exception:
            return []

    def forget(self, memory_id: str) -> bool:
        """Delete one memory by id. Returns True if something was removed."""
        try:
            with self._lock:
                before = len(self._memories)
                self._memories = [m for m in self._memories
                                  if m.get("id") != memory_id]
                if len(self._memories) == before:
                    return False
                self._save()
                return True
        except Exception:
            return False

    def clear(self) -> int:
        """Remove all memories. Returns how many were removed."""
        try:
            with self._lock:
                n = len(self._memories)
                self._memories = []
                self._save()
                return n
        except Exception:
            return 0
