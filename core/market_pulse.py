"""Market sentiment — what the news and the crowd are saying, right now.

core/trade.py already answers "what is the price doing" (RSI, MAs, signal).
This answers the other half: "what is being SAID about it", from three
sources that were each verified reachable without an API key:

    Google News RSS   broad coverage, ~100 headlines per query
    Yahoo Finance RSS finance-desk headlines for the ticker
    StockTwits        trader posts, half of them carrying the author's OWN
                      Bullish/Bearish tag — real labels, not inferred ones

Design decisions worth knowing:

  * StockTwits sentiment uses the POSTER's label where present. That is a
    stated opinion, not a guess, so it is counted separately from headline
    scoring and never blended into it silently.
  * Headlines are scored with a small finance lexicon, not an LLM: it is
    deterministic, instant, and cannot invent a sentiment that isn't in the
    words. Its weakness (no sarcasm/negation modelling) is stated in the
    output rather than hidden.
  * Every source degrades independently. One dead feed reduces confidence
    and is reported as unavailable — it never silently becomes "neutral",
    which would read as a real finding.

Google Trends is deliberately NOT used: its public endpoint needs an
undocumented token handshake that breaks often, and a fragile source is
worse than an absent one. Headline VOLUME is reported instead as an honest
proxy for attention.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

import requests

_UA = {"User-Agent": "Mozilla/5.0 (Macintosh) Yasumi/1.0"}
_TIMEOUT = 9

_GNEWS = "https://news.google.com/rss/search"
_YFIN = "https://feeds.finance.yahoo.com/rss/2.0/headline"
_STWITS = "https://api.stocktwits.com/api/2/streams/symbol/%s.json"

# Finance-tuned lexicon. Weights are deliberately modest: this is a tilt
# indicator, not a prediction.
_POS = {
    "surge": 3, "soar": 3, "rally": 3, "jump": 2, "beat": 2, "beats": 2,
    "record": 2, "upgrade": 3, "upgraded": 3, "outperform": 2, "bullish": 3,
    "gain": 2, "gains": 2, "rise": 2, "rises": 2, "climb": 2, "strong": 2,
    "profit": 2, "growth": 2, "raises": 2, "raised": 2, "buy": 2, "top": 1,
    "boost": 2, "optimistic": 2, "expands": 1, "wins": 2, "approval": 2,
}
_NEG = {
    "plunge": 3, "crash": 3, "slump": 3, "tumble": 3, "fall": 2, "falls": 2,
    "drop": 2, "drops": 2, "downgrade": 3, "downgraded": 3, "bearish": 3,
    "loss": 2, "losses": 2, "miss": 2, "misses": 2, "weak": 2, "cuts": 2,
    "cut": 2, "warning": 2, "warns": 2, "probe": 2, "lawsuit": 2, "sell": 2,
    "selloff": 3, "sell-off": 3, "rout": 3, "fears": 2, "concerns": 2,
    "recall": 2, "layoffs": 2, "bankruptcy": 3, "sink": 2, "sinks": 2,
}
_NEGATORS = {"not", "no", "never", "without", "avoids", "avoided"}


def _score_text(text: str) -> int:
    """Lexicon tilt for one headline. Simple negation flip on the prior word."""
    words = re.findall(r"[a-z'-]+", (text or "").lower())
    total = 0
    for i, w in enumerate(words):
        val = _POS.get(w, 0) - _NEG.get(w, 0)
        if not val:
            continue
        if i and words[i - 1] in _NEGATORS:
            val = -val
        total += val
    return total


def _feed(url: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, str]]:
    try:
        import feedparser
        r = requests.get(url, params=params or {}, headers=_UA, timeout=_TIMEOUT)
        if r.status_code >= 400:
            return []
        parsed = feedparser.parse(r.text)
        out = []
        for e in parsed.entries[:60]:
            title = str(getattr(e, "title", "")).strip()
            if title:
                out.append({"title": title,
                            "link": str(getattr(e, "link", "")),
                            "when": str(getattr(e, "published", ""))})
        return out
    except Exception:
        return []


def _github_trends(symbol: str) -> Dict[str, Any]:
    """GitHub repository trends for developer traction around an asset."""
    try:
        url = "https://api.github.com/search/repositories"
        query = f"{symbol} trading OR {symbol} algorithm OR {symbol} crypto"
        r = requests.get(url, params={"q": query, "sort": "updated"}, headers=_UA, timeout=_TIMEOUT)
        if r.status_code >= 400:
            return {"ok": False}
        data = r.json()
        items = data.get("items", [])[:10]
        if not items:
            return {"ok": True, "score": 0.0, "total": 0, "sample": []}
        
        stars = sum(i.get("stargazers_count", 0) for i in items)
        forks = sum(i.get("forks_count", 0) for i in items)
        
        # Developer momentum score based on recent repo activity (stars/forks)
        # 100 stars or 50 forks among the top 10 recently updated repos is very high momentum
        score = min(3.0, (stars / 100.0) + (forks / 50.0))
        
        sample = []
        for i in items[:3]:
            if i.get("description"):
                sample.append(i["description"][:110])
                
        return {"ok": True, "score": round(score, 2), "total": data.get("total_count", 0),
                "stars": stars, "forks": forks, "sample": sample}
    except Exception:
        return {"ok": False}

def _stocktwits(symbol: str) -> Dict[str, Any]:
    """Trader posts. `labelled` counts only messages the AUTHOR tagged."""
    try:
        r = requests.get(_STWITS % symbol.upper(), headers=_UA, timeout=_TIMEOUT)
        data = json.loads(r.text)          # 200-with-HTML happens; let it raise
        msgs = data.get("messages") or []
    except Exception:
        return {"ok": False}
    bull = bear = 0
    sample: List[str] = []
    for m in msgs:
        tag = ((m.get("entities") or {}).get("sentiment") or {}).get("basic")
        if tag == "Bullish":
            bull += 1
        elif tag == "Bearish":
            bear += 1
        if len(sample) < 4 and (m.get("body") or "").strip():
            sample.append(re.sub(r"\s+", " ", m["body"])[:110])
    return {"ok": True, "total": len(msgs), "bullish": bull, "bearish": bear,
            "labelled": bull + bear, "sample": sample}


def _verdict(score: float) -> str:
    if score >= 1.2:
        return "bullish"
    if score >= 0.4:
        return "leaning bullish"
    if score <= -1.2:
        return "bearish"
    if score <= -0.4:
        return "leaning bearish"
    return "mixed / neutral"


def pulse(symbol: str = "", topic: str = "") -> Dict[str, Any]:
    """Sentiment for a ticker (or a free-text market topic).

    Returns per-source detail plus an overall tilt. Sources that failed are
    listed in `unavailable` so a thin read is never mistaken for a calm
    market.
    """
    symbol = (symbol or "").strip().upper()
    query = topic.strip() if topic.strip() else (
        "%s stock" % symbol if symbol else "stock market today")

    news = _feed(_GNEWS, {"q": query, "hl": "en-US", "gl": "US",
                          "ceid": "US:en"})
    fin = _feed(_YFIN, {"s": symbol, "region": "US", "lang": "en-US"}) \
        if symbol else []
    social = _stocktwits(symbol) if symbol else {"ok": False}
    github = _github_trends(symbol) if symbol else {"ok": False}

    unavailable: List[str] = []
    if not news:
        unavailable.append("Google News")
    if symbol and not fin:
        unavailable.append("Yahoo Finance")
    if symbol and not social.get("ok"):
        unavailable.append("StockTwits")
    if symbol and not github.get("ok"):
        unavailable.append("GitHub")

    headlines = news + fin
    scored = [(_score_text(h["title"]), h["title"]) for h in headlines]
    nonzero = [s for s, _ in scored if s]
    news_score = (sum(nonzero) / len(nonzero)) if nonzero else 0.0

    # crowd score from AUTHOR-TAGGED posts only
    crowd_score = 0.0
    if social.get("ok") and social.get("labelled"):
        b, s_ = social["bullish"], social["bearish"]
        crowd_score = 3.0 * (b - s_) / max(1, b + s_)
        
    github_score = github.get("score", 0.0) if github.get("ok") else 0.0

    # Weighted blend, NOT a plain average. A flat mean let ~15 self-tagged
    # retail posts outvote 80 professional headlines and printed "leaning
    # bullish" over a news tilt of -0.38 with "AI Stocks Crash" in the feed.
    # News carries most of the weight, and the crowd's influence scales with
    # how many tagged posts actually exist (full weight only near ~30).
    _W_NEWS, _W_CROWD, _W_GITHUB = 0.60, 0.20, 0.20
    labelled = social.get("labelled", 0) if social.get("ok") else 0
    crowd_conf = min(1.0, labelled / 30.0)
    
    total_w = _W_NEWS + (_W_CROWD * crowd_conf)
    if github.get("ok"):
        total_w += _W_GITHUB
        
    overall = news_score * _W_NEWS
    if labelled:
        overall += crowd_score * _W_CROWD * crowd_conf
    if github.get("ok"):
        overall += github_score * _W_GITHUB
        
    overall = overall / max(0.01, total_w)

    top_pos = sorted([x for x in scored if x[0] > 0], reverse=True)[:3]
    top_neg = sorted([x for x in scored if x[0] < 0])[:3]

    return {
        "ok": bool(headlines) or bool(social.get("ok")) or bool(github.get("ok")),
        "symbol": symbol, "query": query,
        "verdict": _verdict(overall),
        "overall_score": round(overall, 2),
        "news": {
            "headline_count": len(headlines),
            "scored": len(nonzero),
            "score": round(news_score, 2),
            "bullish_headlines": [t for _, t in top_pos],
            "bearish_headlines": [t for _, t in top_neg],
        },
        "crowd": ({"posts": social.get("total", 0),
                   "labelled": social.get("labelled", 0),
                   "bullish": social.get("bullish", 0),
                   "bearish": social.get("bearish", 0),
                   "score": round(crowd_score, 2),
                   "sample": social.get("sample", [])}
                  if social.get("ok") else None),
        "github": ({"total": github.get("total", 0),
                    "stars": github.get("stars", 0),
                    "forks": github.get("forks", 0),
                    "score": round(github_score, 2),
                    "sample": github.get("sample", [])}
                   if github.get("ok") else None),
        "attention": len(news),          # headline volume ≈ how much interest
        "unavailable": unavailable,
        "caveat": ("Headline scoring is a keyword lexicon — it misses sarcasm "
                   "and complex negation. Crowd figures are the posters' own "
                   "Bullish/Bearish tags. GitHub score implies developer momentum. "
                   "This is sentiment, not a forecast, and not financial advice."),
    }


def summarize(p: Dict[str, Any]) -> str:
    """Human-readable pulse, for the chat and the Trade view."""
    if not p.get("ok"):
        return ("I couldn't reach any market-sentiment source right now (%s)."
                % ", ".join(p.get("unavailable") or ["all sources"]))
    who = p["symbol"] or p["query"]
    out = ["Market sentiment for %s: %s (score %+.2f)"
           % (who, p["verdict"].upper(), p["overall_score"])]
    n = p["news"]
    out.append("• News: %d headlines, %d carried sentiment (tilt %+.2f)"
               % (n["headline_count"], n["scored"], n["score"]))
    for t in n["bullish_headlines"][:2]:
        out.append("    ↑ %s" % t[:110])
    for t in n["bearish_headlines"][:2]:
        out.append("    ↓ %s" % t[:110])
    c = p.get("crowd")
    if c and c["labelled"]:
        out.append("• Traders (StockTwits): %d bullish vs %d bearish of %d "
                   "tagged posts" % (c["bullish"], c["bearish"], c["labelled"]))
    gh = p.get("github")
    if gh and gh.get("total"):
        out.append("• GitHub Activity: %d related repos, %d stars, %d forks (momentum score %+.2f)"
                   % (gh["total"], gh["stars"], gh["forks"], gh["score"]))
    out.append("• Attention: %d recent headlines" % p["attention"])
    if p.get("unavailable"):
        out.append("• Unavailable: %s (so this read is thinner than usual)"
                   % ", ".join(p["unavailable"]))
    out.append("Note: %s" % p["caveat"])
    return "\n".join(out)
