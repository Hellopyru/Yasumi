"""EVENTS feed for Yasumi — headlines via RSS (Forbes, IGN, The Verge,
Apple Newsroom, NY Times).

Public API (used by server/app.py and the tools registry):

    sources() -> [{"id","label","color"}, ...]
    fetch(source=None, limit=12, ttl_minutes=15, force=False) -> {
        "items": [...], "fetched_at": epoch float, "errors": {id: msg}
    }

Design notes:
- Feeds are downloaded with requests (timeout=8) and handed to
  feedparser.parse() as bytes — feedparser's own URL fetching has no
  timeout, so it is never allowed to hit the network itself.
- All sources are fetched concurrently; one failing source never breaks
  the others (it just shows up in "errors").
- Per-source in-memory TTL cache, guarded by a lock (FastAPI threads).
- Everything returned is plain JSON-serializable Python.
"""

from __future__ import annotations

import calendar
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional

import feedparser
import requests
from bs4 import BeautifulSoup

SOURCES: List[Dict[str, str]] = [
    {"id": "forbes", "label": "Forbes",    "color": "#c9a227",
     "url": "https://www.forbes.com/business/feed/"},
    {"id": "ign",    "label": "IGN",       "color": "#d5383d",
     "url": "https://feeds.feedburner.com/ign/all"},
    {"id": "verge",  "label": "The Verge", "color": "#5a4fff",
     "url": "https://www.theverge.com/rss/index.xml"},
    {"id": "apple",  "label": "Apple",     "color": "#a6b1bb",
     "url": "https://www.apple.com/newsroom/rss-feed.rss"},
    {"id": "nyt",    "label": "NY Times",  "color": "#e8e8e8",
     "url": "https://rss.nytimes.com/services/xml/rss/nyt/HomePage.xml"},
]

_BY_ID: Dict[str, Dict[str, str]] = {s["id"]: s for s in SOURCES}

REQUEST_TIMEOUT = 8
USER_AGENT = "Yasumi/1.0"
SUMMARY_MAX = 220

# per-source cache: {source_id: {"time": epoch, "items": [...]}}
_cache: Dict[str, Dict[str, Any]] = {}
_cache_lock = threading.Lock()


def sources() -> List[Dict[str, str]]:
    """The list of feed sources (id / label / accent color) for the UI."""
    return [{"id": s["id"], "label": s["label"], "color": s["color"]}
            for s in SOURCES]


def _plain_text(html: str) -> str:
    """HTML → collapsed plain text, truncated to SUMMARY_MAX chars."""
    if not html:
        return ""
    try:
        text = BeautifulSoup(html, "html.parser").get_text(" ")
    except Exception:
        text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > SUMMARY_MAX:
        text = text[:SUMMARY_MAX - 1].rstrip() + "…"
    return text


def _entry_published(entry: Any) -> Optional[float]:
    for key in ("published_parsed", "updated_parsed"):
        st = entry.get(key) if hasattr(entry, "get") else getattr(entry, key, None)
        if st:
            try:
                return float(calendar.timegm(st))
            except (TypeError, ValueError, OverflowError):
                continue
    return None


def _entry_html_blobs(entry: Any) -> List[str]:
    """All HTML fragments attached to an entry (summary + content blocks)."""
    blobs: List[str] = []
    summary = entry.get("summary") or entry.get("description") or ""
    if summary:
        blobs.append(summary)
    for c in entry.get("content") or []:
        value = c.get("value") if isinstance(c, dict) else getattr(c, "value", "")
        if value:
            blobs.append(value)
    return blobs


def _entry_image(entry: Any) -> Optional[str]:
    for m in entry.get("media_content") or []:
        url = (m or {}).get("url")
        medium = (m or {}).get("medium", "")
        mtype = (m or {}).get("type", "") or ""
        if url and (medium == "image" or mtype.startswith("image")
                    or (not medium and not mtype)):
            return str(url)
    for m in entry.get("media_thumbnail") or []:
        url = (m or {}).get("url")
        if url:
            return str(url)
    for enc in entry.get("enclosures") or []:
        url = (enc or {}).get("href") or (enc or {}).get("url")
        etype = (enc or {}).get("type", "") or ""
        if url and etype.startswith("image"):
            return str(url)
    for blob in _entry_html_blobs(entry):
        try:
            img = BeautifulSoup(blob, "html.parser").find("img")
        except Exception:
            img = None
        if img is not None:
            src = img.get("src")
            if src:
                return str(src)
    return None


def _parse_entry(entry: Any, src: Dict[str, str]) -> Optional[Dict[str, Any]]:
    title = str(entry.get("title") or "").strip()
    link = str(entry.get("link") or "").strip()
    if not title and not link:
        return None
    summary_html = ""
    blobs = _entry_html_blobs(entry)
    if blobs:
        summary_html = blobs[0]
    return {
        "source": src["id"],
        "source_label": src["label"],
        "title": title,
        "link": link,
        "published": _entry_published(entry),
        "summary": _plain_text(summary_html),
        "image": _entry_image(entry),
    }


def _fetch_source(src: Dict[str, str], cap: int) -> List[Dict[str, Any]]:
    """Download and parse one feed. May raise — caller handles errors."""
    resp = requests.get(src["url"], timeout=REQUEST_TIMEOUT,
                        headers={"User-Agent": USER_AGENT})
    resp.raise_for_status()
    parsed = feedparser.parse(resp.content)
    if not parsed.entries and not parsed.get("version"):
        # 200 OK but the body isn't a feed (error page, empty response…):
        # surface it in "errors" instead of silently caching an empty list.
        raise ValueError("response is not a valid RSS/Atom feed")
    items: List[Dict[str, Any]] = []
    for entry in parsed.entries[: max(cap, 1) * 2]:
        try:
            item = _parse_entry(entry, src)
        except Exception:
            continue
        if item:
            items.append(item)
        if len(items) >= cap:
            break
    return items


def _get_source_items(src: Dict[str, str], cap: int, ttl_seconds: float,
                      force: bool) -> List[Dict[str, Any]]:
    """Cached fetch of a single source. May raise on network/parse failure."""
    now = time.time()
    if not force:
        with _cache_lock:
            entry = _cache.get(src["id"])
            if entry and (now - entry["time"]) < ttl_seconds \
                    and len(entry["items"]) >= min(cap, len(entry["items"])) \
                    and entry.get("cap", 0) >= cap:
                return list(entry["items"][:cap])
    items = _fetch_source(src, cap)
    with _cache_lock:
        _cache[src["id"]] = {"time": time.time(), "items": list(items),
                             "cap": cap}
    return items


def fetch(source: Optional[str] = None, limit: int = 12,
          ttl_minutes: int = 15, force: bool = False) -> Dict[str, Any]:
    """Fetch headlines. Never raises.

    source=None  → all sources merged (sorted by published desc, cap limit*3)
    source="ign" → just that source (cap = limit)
    """
    try:
        limit = max(1, int(limit))
    except (TypeError, ValueError):
        limit = 12
    try:
        ttl_seconds = max(0.0, float(ttl_minutes)) * 60.0
    except (TypeError, ValueError):
        ttl_seconds = 15 * 60.0

    errors: Dict[str, str] = {}
    items: List[Dict[str, Any]] = []

    if source is not None and str(source).strip():
        src = _BY_ID.get(str(source).strip().lower())
        if src is None:
            return {"items": [], "fetched_at": float(time.time()),
                    "errors": {str(source): "unknown source"}}
        targets = [src]
        per_cap = limit
        total_cap = limit
    else:
        targets = SOURCES
        per_cap = limit
        total_cap = limit * 3

    try:
        with ThreadPoolExecutor(max_workers=5) as pool:
            futures = {
                pool.submit(_get_source_items, s, per_cap, ttl_seconds, force): s
                for s in targets
            }
            for fut in as_completed(futures):
                s = futures[fut]
                try:
                    items.extend(fut.result())
                except Exception as exc:
                    errors[s["id"]] = str(exc)[:200] or exc.__class__.__name__
    except Exception as exc:  # executor itself blowing up — never raise
        for s in targets:
            errors.setdefault(s["id"], str(exc)[:200] or "fetch failed")

    # merge: newest first, undated items last
    items.sort(key=lambda it: (it["published"] is None,
                               -(it["published"] or 0.0)))
    items = items[:total_cap]

    return {
        "items": items,
        "fetched_at": float(time.time()),
        "errors": errors,
    }
