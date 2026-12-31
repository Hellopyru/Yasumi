"""Model-free RAG — retrieval over your own files with no embedder at all.

core/knowledge.py does vector recall, but it needs an embedding model, so it
serves nothing when Yasumi runs without one. This module closes that gap: a
BM25 lexical index (Okapi BM25, the standard sparse retriever) built with
numpy only. It has no weights, no daemon, and no network — so it works
identically whether or not a language model is loaded.

Retrieval is combined with the EXTRACTIVE reader in core/nolm.py, so an
answer is always a verbatim quote from one of your documents plus the file
it came from. The system therefore cannot fabricate a citation: if nothing
scores high enough, it says nothing.

    index(paths)          -> Stats     build/refresh the index
    search(query, k=5)    -> [Chunk]   ranked passages
    answer(query)         -> Optional[Answer]  quoted answer + source file

Design notes:
  * chunking is sentence-aware with overlap, so a fact split across a
    boundary is still retrievable.
  * the index is a plain JSON sidecar; loading is lazy and cached.
  * every public call is exception-safe — retrieval must never break a turn.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

_TOKEN = re.compile(r"[A-Za-z0-9']+")
_STOP = frozenset("""a an the is are was were be been being of in on at to for
from by with about as into and or but if then than that this these those it its
do does did done can could would should will shall may might must have has had
i you he she they we our us them there here""".split())

_CHUNK_CHARS = 900
_OVERLAP = 180
_MAX_FILE_BYTES = 4_000_000
_TEXT_EXT = {".txt", ".md", ".markdown", ".py", ".js", ".ts", ".json", ".yaml",
             ".yml", ".csv", ".html", ".htm", ".rst", ".log", ".c", ".cpp",
             ".h", ".java", ".go", ".rs", ".sh", ".sql", ".ini", ".cfg"}
_RICH_EXT = {".pdf", ".docx", ".rtf", ".odt"}

_K1, _B = 1.5, 0.75


@dataclass
class Chunk:
    text: str
    source: str
    score: float = 0.0


@dataclass
class Stats:
    files: int = 0
    chunks: int = 0
    skipped: List[str] = field(default_factory=list)
    seconds: float = 0.0


def _tokens(text: str) -> List[str]:
    return [w for w in _TOKEN.findall((text or "").lower())
            if w not in _STOP and len(w) > 1]


def _index_path(root: str) -> str:
    return os.path.join(root, "rag_index.json")


def _read(path: str) -> str:
    """Plain text directly; rich formats through the existing reader."""
    ext = os.path.splitext(path)[1].lower()
    try:
        if os.path.getsize(path) > _MAX_FILE_BYTES:
            return ""
        if ext in _RICH_EXT:
            from core.tools import _tool_read_file
            out = _tool_read_file({"path": path})
            return "" if out.startswith(("Couldn't", "That")) else out
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    except Exception:
        return ""


def _chunk(text: str) -> List[str]:
    """Sentence-aware windows with overlap so a fact spanning a boundary is
    still findable."""
    text = re.sub(r"[ \t]+", " ", text or "").strip()
    if not text:
        return []
    out, start = [], 0
    while start < len(text):
        end = min(len(text), start + _CHUNK_CHARS)
        if end < len(text):
            cut = text.rfind(". ", start + _CHUNK_CHARS // 2, end)
            if cut != -1:
                end = cut + 1
        piece = text[start:end].strip()
        if len(piece) > 60:
            out.append(piece)
        if end >= len(text):
            break
        start = max(start + 1, end - _OVERLAP)
    return out


def _walk(paths: List[str]) -> List[str]:
    files: List[str] = []
    for p in paths:
        p = os.path.expanduser(p)
        if os.path.isfile(p):
            files.append(p)
            continue
        for dirpath, dirnames, names in os.walk(p):
            dirnames[:] = [d for d in dirnames
                           if not d.startswith((".", "__")) and
                           d not in ("node_modules", "venv", ".venv", "dist")]
            for n in names:
                if os.path.splitext(n)[1].lower() in (_TEXT_EXT | _RICH_EXT):
                    files.append(os.path.join(dirpath, n))
    return files


def index(paths: List[str], data_dir: str) -> Stats:
    """Build the BM25 index over `paths`. Safe to re-run; replaces the index."""
    t0 = time.time()
    st = Stats()
    docs: List[Dict[str, Any]] = []
    try:
        for path in _walk(paths or []):
            body = _read(path)
            if not body.strip():
                st.skipped.append(path)
                continue
            pieces = _chunk(body)
            if not pieces:
                continue
            st.files += 1
            for piece in pieces:
                docs.append({"t": piece, "s": path})
        st.chunks = len(docs)
        payload = {"built": time.time(), "docs": docs}
        os.makedirs(data_dir, exist_ok=True)
        tmp = _index_path(data_dir) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, _index_path(data_dir))
        _CACHE["key"] = None
    except Exception as exc:
        st.skipped.append("index error: %s" % exc)
    st.seconds = time.time() - t0
    return st


_CACHE: Dict[str, Any] = {"key": None, "docs": [], "tf": [], "df": {},
                          "len": None, "avg": 0.0}


def _load(data_dir: str) -> bool:
    """Load + precompute term frequencies once; cached by file mtime."""
    path = _index_path(data_dir)
    try:
        key = "%s:%s" % (path, os.path.getmtime(path))
    except Exception:
        return False
    if _CACHE["key"] == key:
        return bool(_CACHE["docs"])
    try:
        with open(path, "r", encoding="utf-8") as f:
            docs = (json.load(f) or {}).get("docs") or []
    except Exception:
        return False
    tf: List[Dict[str, int]] = []
    df: Dict[str, int] = {}
    lengths: List[int] = []
    for d in docs:
        counts: Dict[str, int] = {}
        toks = _tokens(d.get("t", ""))
        for w in toks:
            counts[w] = counts.get(w, 0) + 1
        tf.append(counts)
        lengths.append(max(1, len(toks)))
        for w in counts:
            df[w] = df.get(w, 0) + 1
    _CACHE.update(key=key, docs=docs, tf=tf, df=df,
                  len=np.array(lengths, dtype=np.float32),
                  avg=float(np.mean(lengths)) if lengths else 1.0)
    return bool(docs)


def search(query: str, data_dir: str, k: int = 5) -> List[Chunk]:
    """Okapi BM25 ranking. Returns [] when nothing is indexed or matches."""
    try:
        if not _load(data_dir):
            return []
        q = _tokens(query)
        if not q:
            return []
        docs, tf, df = _CACHE["docs"], _CACHE["tf"], _CACHE["df"]
        lengths, avg = _CACHE["len"], _CACHE["avg"] or 1.0
        n = len(docs)
        scores = np.zeros(n, dtype=np.float32)
        for term in set(q):
            n_q = df.get(term, 0)
            if not n_q:
                continue
            # BM25 idf, floored so a very common term can't score negative
            idf = math.log(1.0 + (n - n_q + 0.5) / (n_q + 0.5))
            freqs = np.array([c.get(term, 0) for c in tf], dtype=np.float32)
            denom = freqs + _K1 * (1.0 - _B + _B * (lengths / avg))
            scores += idf * ((freqs * (_K1 + 1.0)) / np.maximum(denom, 1e-6))
        if not float(scores.max(initial=0.0)):
            return []
        top = np.argsort(-scores)[:max(1, k)]
        return [Chunk(text=docs[i]["t"], source=docs[i]["s"],
                      score=float(scores[i]))
                for i in top if scores[i] > 0]
    except Exception:
        return []


def answer(query: str, data_dir: str):
    """Quote an answer out of the indexed documents, or return None.

    Uses the extractive reader in core/nolm.py, so the reply is verbatim
    source text with the file it came from — never generated prose.
    """
    try:
        from core import nolm
        hits = search(query, data_dir, k=4)
        if not hits:
            return None
        for h in hits:
            got = nolm._extract(query, h.text)
            if got:
                return nolm.Answer(text=got, source=h.source, kind="extractive")
        # nothing sentence-level matched: hand back the best passage itself
        best = hits[0]
        return nolm.Answer(text=best.text[:600], source=best.source,
                           kind="extractive")
    except Exception:
        return None
