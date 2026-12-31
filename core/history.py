"""Session history for Yasumi — SQLite-backed (WAL), same public API.

Chats used to be one JSON file per session under data/sessions/. That was
fine at small scale but rewrote a whole file on every appended message and
kept no index. This store moves them into data/yasumi_state.db with
Write-Ahead Logging, so an append is a single indexed INSERT and a list is
one ordered query.

The public surface is unchanged — create_session / get / append / rename /
delete / clear_all / list_sessions all behave exactly as before and return
the same dict shapes — so every caller (server/app.py, core/yasumi.py) keeps
working untouched.

On first run it imports any pre-existing data/sessions/*.json (idempotently,
by id) and LEAVES the JSON files in place as a cold backup rather than
deleting user data. Never raises out of its public methods.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from core import crypto

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id      TEXT PRIMARY KEY,
    title   TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    session_id TEXT NOT NULL,
    seq        INTEGER NOT NULL,
    role       TEXT NOT NULL,
    content    TEXT NOT NULL,
    ts         REAL NOT NULL,
    meta       TEXT,
    PRIMARY KEY (session_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id);
"""


def _clean_id(session_id: str) -> str:
    return "".join(c for c in str(session_id or "") if c.isalnum() or c in "-_")


class HistoryStore:
    def __init__(self, root: str) -> None:
        # `root` stays the old data/sessions dir (for migration + compat);
        # the DB lives one level up as data/yasumi_state.db
        self.root = root
        os.makedirs(root, exist_ok=True)
        self._lock = threading.Lock()
        db_path = os.path.join(os.path.dirname(root) or ".", "yasumi_state.db")
        self._conn: Optional[sqlite3.Connection] = None
        try:
            self._conn = sqlite3.connect(db_path, check_same_thread=False)
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()
        except Exception:
            self._conn = None
        self._migrate_json()

    def create_session(self, title: Optional[str] = None) -> Dict[str, Any]:
        now = time.time()
        session = {"id": uuid.uuid4().hex[:12], "title": title or "",
                   "created": now, "updated": now, "messages": []}
        if self._conn:
            with self._lock:
                try:
                    self._conn.execute(
                        "INSERT OR REPLACE INTO sessions(id,title,created,updated)"
                        " VALUES(?,?,?,?)",
                        (session["id"], session["title"], now, now))
                    self._conn.commit()
                except Exception:
                    pass
        return session

    def get(self, session_id: str) -> Optional[Dict[str, Any]]:
        if not self._conn:
            return None
        sid = _clean_id(session_id)
        with self._lock:
            try:
                row = self._conn.execute(
                    "SELECT id,title,created,updated FROM sessions WHERE id=?",
                    (sid,)).fetchone()
                if row is None:
                    return None
                msgs_rows = self._conn.execute(
                    "SELECT role,content,ts,meta FROM messages WHERE session_id=? "
                    "ORDER BY seq", (sid,)).fetchall()
            except Exception:
                return None
        messages: List[Dict[str, Any]] = []
        for role, content, ts, meta in msgs_rows:
            m: Dict[str, Any] = {"role": role, "content": crypto.decrypt(content), "ts": ts}
            if meta:
                try:
                    m["meta"] = json.loads(meta)
                except Exception:
                    pass
            messages.append(m)
        return {"id": row[0], "title": row[1], "created": row[2],
                "updated": row[3], "messages": messages}

    def append(self, session_id: str, role: str, content: str,
               meta: Optional[Dict[str, Any]] = None) -> None:
        if not self._conn:
            return
        sid = _clean_id(session_id)
        now = time.time()
        meta_json = None
        if meta:
            try:
                meta_json = json.dumps(meta, ensure_ascii=False)
            except Exception:
                meta_json = None
        with self._lock:
            try:
                # auto-create the session row if it doesn't exist yet
                self._conn.execute(
                    "INSERT OR IGNORE INTO sessions(id,title,created,updated) "
                    "VALUES(?,?,?,?)", (sid, "", now, now))
                nxt = self._conn.execute(
                    "SELECT COALESCE(MAX(seq),-1)+1 FROM messages WHERE session_id=?",
                    (sid,)).fetchone()[0]
                self._conn.execute(
                    "INSERT INTO messages(session_id,seq,role,content,ts,meta) "
                    "VALUES(?,?,?,?,?,?)",
                    (sid, nxt, role, crypto.encrypt(content), now, meta_json))
                self._conn.execute(
                    "UPDATE sessions SET updated=? WHERE id=?", (now, sid))
                self._conn.commit()
            except Exception:
                try:
                    self._conn.rollback()
                except Exception:
                    pass

    def rename(self, session_id: str, title: str) -> None:
        if not self._conn:
            return
        with self._lock:
            try:
                self._conn.execute("UPDATE sessions SET title=? WHERE id=?",
                                   (title, _clean_id(session_id)))
                self._conn.commit()
            except Exception:
                pass

    def delete(self, session_id: str) -> bool:
        if not self._conn:
            return False
        sid = _clean_id(session_id)
        with self._lock:
            try:
                cur = self._conn.execute("DELETE FROM sessions WHERE id=?", (sid,))
                self._conn.execute("DELETE FROM messages WHERE session_id=?", (sid,))
                self._conn.commit()
                return (cur.rowcount or 0) > 0
            except Exception:
                return False

    def clear_all(self) -> int:
        if not self._conn:
            return 0
        with self._lock:
            try:
                n = self._conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
                self._conn.execute("DELETE FROM messages")
                self._conn.execute("DELETE FROM sessions")
                self._conn.commit()
                return int(n)
            except Exception:
                return 0

    def list_sessions(self) -> List[Dict[str, Any]]:
        if not self._conn:
            return []
        with self._lock:
            try:
                rows = self._conn.execute(
                    "SELECT id,title,created,updated FROM sessions "
                    "ORDER BY updated DESC").fetchall()
                out: List[Dict[str, Any]] = []
                for sid, title, created, updated in rows:
                    first = self._conn.execute(
                        "SELECT content FROM messages WHERE session_id=? AND "
                        "role='user' ORDER BY seq LIMIT 1", (sid,)).fetchone()
                    count = self._conn.execute(
                        "SELECT COUNT(*) FROM messages WHERE session_id=?",
                        (sid,)).fetchone()[0]
                    preview = (crypto.decrypt(first[0])[:120] if first and first[0] else "")
                    out.append({
                        "id": sid,
                        "title": title or preview[:40] or "Untitled",
                        "created": created, "updated": updated,
                        "message_count": int(count), "preview": preview,
                    })
                return out
            except Exception:
                return []

    def _migrate_json(self) -> None:
        """Import any legacy data/sessions/*.json once (idempotent by id).
        Leaves the JSON files in place as a cold backup — never deletes."""
        if not self._conn:
            return
        try:
            names = [n for n in os.listdir(self.root) if n.endswith(".json")]
        except Exception:
            return
        for name in names:
            try:
                with open(os.path.join(self.root, name), "r",
                          encoding="utf-8") as f:
                    s = json.load(f)
            except Exception:
                continue
            sid = _clean_id(s.get("id") or name[:-5])
            if not sid:
                continue
            with self._lock:
                try:
                    exists = self._conn.execute(
                        "SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone()
                    if exists:
                        continue
                    created = float(s.get("created") or time.time())
                    updated = float(s.get("updated") or created)
                    self._conn.execute(
                        "INSERT INTO sessions(id,title,created,updated) "
                        "VALUES(?,?,?,?)",
                        (sid, s.get("title") or "", created, updated))
                    for i, m in enumerate(s.get("messages") or []):
                        meta = m.get("meta")
                        meta_json = None
                        if meta:
                            try:
                                meta_json = json.dumps(meta, ensure_ascii=False)
                            except Exception:
                                meta_json = None
                        self._conn.execute(
                            "INSERT INTO messages(session_id,seq,role,content,ts,meta) "
                            "VALUES(?,?,?,?,?,?)",
                            (sid, i, m.get("role") or "", crypto.encrypt(m.get("content") or ""),
                             float(m.get("ts") or created), meta_json))
                    self._conn.commit()
                except Exception:
                    try:
                        self._conn.rollback()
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
