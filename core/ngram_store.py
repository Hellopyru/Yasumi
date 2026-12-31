"""SQLite-backed n-gram store for Yasumi's typing predictor.

Replaces the old flat `model.json`, which was rewritten in full on every
learned message — an O(n) write that grows without bound and, being plain
text, sat on disk as a readable log of everything the user ever typed.

This store instead does incremental, indexed UPSERTs: learning a message
touches only the handful of rows for its tokens, and a prediction is a few
primary-key lookups. Insert and lookup stay sub-millisecond regardless of
how much history has accumulated.

  • WAL journal + synchronous=NORMAL  — durable, fast, non-blocking reads.
  • composite primary keys            — cover every access path, no scans.
  • per-row `ts`                      — lets the pruner drop stale typos.

Never raises out of its public methods: a locked/corrupt DB degrades to
"no prediction / no learning", never to a broken chat.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from typing import Dict, List, Optional, Tuple

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS unigrams (
    word  TEXT PRIMARY KEY,
    count INTEGER NOT NULL,
    ts    INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS bigrams (
    c1    TEXT NOT NULL,
    w     TEXT NOT NULL,
    count INTEGER NOT NULL,
    ts    INTEGER NOT NULL,
    PRIMARY KEY (c1, w)
);
CREATE TABLE IF NOT EXISTS trigrams (
    c1    TEXT NOT NULL,
    c2    TEXT NOT NULL,
    w     TEXT NOT NULL,
    count INTEGER NOT NULL,
    ts    INTEGER NOT NULL,
    PRIMARY KEY (c1, c2, w)
);
"""
# NOTE: the composite PKs (c1,w) and (c1,c2,w) already index the leftmost
# columns, so `WHERE c1=?` and `WHERE c1=? AND c2=?` are index range scans —
# no separate indexes needed. The unigram PK likewise powers prefix scans.


class NGramStore:
    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        self._conn: Optional[sqlite3.Connection] = None
        try:
            os.makedirs(os.path.dirname(db_path), exist_ok=True)
            # shared across uvicorn worker threads → check_same_thread=False,
            # with self._lock serialising every access
            self._conn = sqlite3.connect(db_path, check_same_thread=False)
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()
        except Exception:
            self._conn = None

    def available(self) -> bool:
        return self._conn is not None

    def learn_tokens(self, toks: List[str]) -> None:
        """One message's tokens → incremental UPSERTs in a single txn."""
        if not self._conn or not toks:
            return
        now = int(time.time())
        with self._lock:
            try:
                c = self._conn
                for i, w in enumerate(toks):
                    c.execute(
                        "INSERT INTO unigrams(word,count,ts) VALUES(?,1,?) "
                        "ON CONFLICT(word) DO UPDATE SET count=count+1, ts=?",
                        (w, now, now))
                    if i >= 1:
                        c.execute(
                            "INSERT INTO bigrams(c1,w,count,ts) VALUES(?,?,1,?) "
                            "ON CONFLICT(c1,w) DO UPDATE SET count=count+1, ts=?",
                            (toks[i - 1], w, now, now))
                    if i >= 2:
                        c.execute(
                            "INSERT INTO trigrams(c1,c2,w,count,ts) "
                            "VALUES(?,?,?,1,?) ON CONFLICT(c1,c2,w) DO UPDATE "
                            "SET count=count+1, ts=?",
                            (toks[i - 2], toks[i - 1], w, now, now))
                c.execute(
                    "INSERT INTO meta(key,value) VALUES('learned_messages',1) "
                    "ON CONFLICT(key) DO UPDATE SET value=value+1")
                c.commit()
            except Exception:
                try:
                    self._conn.rollback()
                except Exception:
                    pass

    def bigram_continuations(self, c1: str) -> Dict[str, int]:
        return self._map("SELECT w,count FROM bigrams WHERE c1=?", (c1,))

    def trigram_continuations(self, c1: str, c2: str) -> Dict[str, int]:
        return self._map(
            "SELECT w,count FROM trigrams WHERE c1=? AND c2=?", (c1, c2))

    def unigram_prefix(self, prefix: str, limit: int = 60
                       ) -> List[Tuple[str, int]]:
        """Words beginning with `prefix`, most frequent first (index range)."""
        if not self._conn or not prefix:
            return []
        hi = prefix[:-1] + chr(ord(prefix[-1]) + 1)   # exclusive upper bound
        with self._lock:
            try:
                rows = self._conn.execute(
                    "SELECT word,count FROM unigrams "
                    "WHERE word>=? AND word<? ORDER BY count DESC LIMIT ?",
                    (prefix, hi, limit)).fetchall()
                return [(r[0], r[1]) for r in rows]
            except Exception:
                return []

    def _map(self, sql: str, params: tuple) -> Dict[str, int]:
        if not self._conn:
            return {}
        with self._lock:
            try:
                return {r[0]: r[1] for r in
                        self._conn.execute(sql, params).fetchall()}
            except Exception:
                return {}

    def learned_messages(self) -> int:
        if not self._conn:
            return 0
        with self._lock:
            try:
                row = self._conn.execute(
                    "SELECT value FROM meta WHERE key='learned_messages'"
                ).fetchone()
                return int(row[0]) if row else 0
            except Exception:
                return 0

    def counts(self) -> Tuple[int, int]:
        """(vocabulary size, total bigram+trigram patterns)."""
        if not self._conn:
            return (0, 0)
        with self._lock:
            try:
                u = self._conn.execute("SELECT COUNT(*) FROM unigrams").fetchone()[0]
                b = self._conn.execute("SELECT COUNT(*) FROM bigrams").fetchone()[0]
                t = self._conn.execute("SELECT COUNT(*) FROM trigrams").fetchone()[0]
                return (int(u), int(b) + int(t))
            except Exception:
                return (0, 0)

    def prune_stale(self, older_than_days: int = 7) -> int:
        """Delete count==1 rows (typos/one-offs) untouched for N days."""
        if not self._conn:
            return 0
        cutoff = int(time.time()) - older_than_days * 86400
        removed = 0
        with self._lock:
            try:
                for table in ("unigrams", "bigrams", "trigrams"):
                    cur = self._conn.execute(
                        "DELETE FROM %s WHERE count<=1 AND ts<?" % table,
                        (cutoff,))
                    removed += cur.rowcount or 0
                self._conn.commit()
            except Exception:
                try:
                    self._conn.rollback()
                except Exception:
                    pass
        return removed

    def migrate_from_json(self, json_path: str) -> bool:
        """One-time import of a legacy model.json, then delete it.

        Returns True if a migration ran. Safe to call every startup: it
        no-ops once the DB already holds data or the JSON is gone.
        """
        if not self._conn or not os.path.exists(json_path):
            return False
        if self.learned_messages() > 0 or self.counts()[0] > 0:
            # DB already populated — retire the stale plaintext file
            self._retire_json(json_path)
            return False
        try:
            import json
            with open(json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return False
        now = int(time.time())
        with self._lock:
            try:
                c = self._conn
                for word, cnt in (data.get("unigrams") or {}).items():
                    c.execute("INSERT OR REPLACE INTO unigrams(word,count,ts) "
                              "VALUES(?,?,?)", (word, int(cnt), now))
                for c1, cont in (data.get("bigrams") or {}).items():
                    if isinstance(cont, dict):
                        for w, cnt in cont.items():
                            c.execute("INSERT OR REPLACE INTO "
                                      "bigrams(c1,w,count,ts) VALUES(?,?,?,?)",
                                      (c1, w, int(cnt), now))
                for ctx, cont in (data.get("trigrams") or {}).items():
                    parts = ctx.split(" ")
                    if len(parts) == 2 and isinstance(cont, dict):
                        for w, cnt in cont.items():
                            c.execute("INSERT OR REPLACE INTO "
                                      "trigrams(c1,c2,w,count,ts) "
                                      "VALUES(?,?,?,?,?)",
                                      (parts[0], parts[1], w, int(cnt), now))
                lm = int(data.get("learned_messages") or 0)
                c.execute("INSERT INTO meta(key,value) VALUES('learned_messages',?) "
                          "ON CONFLICT(key) DO UPDATE SET value=?", (lm, lm))
                c.commit()
            except Exception:
                try:
                    self._conn.rollback()
                except Exception:
                    pass
                return False
        self._retire_json(json_path)
        return True

    @staticmethod
    def _retire_json(json_path: str) -> None:
        # eradicate the flat file (it doubled as a plaintext keystroke log)
        try:
            os.remove(json_path)
        except Exception:
            pass

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.commit()
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None
