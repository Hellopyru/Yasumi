"""TRADE engine for Yasumi — live Yahoo Finance quotes, technical analysis,
and a short-horizon statistical forecast.

Public API (called by server/app.py and core/tools.py):
    quote(symbol)                       -> dict (ok/err shaped)
    movers(symbols)                     -> list of quote() dicts
    analyze(symbol, days=5, period=..)  -> dict (ok/err shaped)

Everything returned is JSON-serializable (no numpy scalars, no NaN, no
datetimes). Public functions never raise.
"""

from __future__ import annotations

import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
import yfinance as yf
from core import market_pulse

DISCLAIMER = ("Statistical projection from historical prices — not financial "
              "advice. Markets are not reliably predictable.")

def _clean(x: Any, ndigits: int = 4) -> Any:
    """Recursively make a structure JSON-safe: numpy scalars -> python,
    NaN/inf -> None, floats rounded."""
    if x is None or isinstance(x, (bool, str)):
        return x
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (np.floating,)):
        x = float(x)
    if isinstance(x, int):
        return x
    if isinstance(x, float):
        if math.isnan(x) or math.isinf(x):
            return None
        return round(x, ndigits)
    if isinstance(x, np.ndarray):
        return [_clean(v, ndigits) for v in x.tolist()]
    if isinstance(x, dict):
        return {str(k): _clean(v, ndigits) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v, ndigits) for v in x]
    if isinstance(x, (pd.Timestamp,)):
        return x.strftime("%Y-%m-%d")
    # last resort — stringify unknown objects
    return str(x)


def _f(value: Any) -> Optional[float]:
    """Coerce to a finite float or None."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    return v


def quote(symbol: Any) -> Dict[str, Any]:
    """Live quote for one symbol. Never raises."""
    sym = str(symbol or "").strip().upper()
    if not sym:
        return {"ok": False, "symbol": sym, "error": "empty symbol"}
    try:
        t = yf.Ticker(sym)

        price = prev = currency = mcap = volume = name = None
        day_open = day_high = day_low = None
        year_high = year_low = avg_volume = None

        try:
            fi = t.fast_info
            price = _f(getattr(fi, "last_price", None))
            prev = _f(getattr(fi, "previous_close", None))
            currency = getattr(fi, "currency", None)
            mcap = _f(getattr(fi, "market_cap", None))
            volume = _f(getattr(fi, "last_volume", None))
            day_open = _f(getattr(fi, "open", None))
            day_high = _f(getattr(fi, "day_high", None))
            day_low = _f(getattr(fi, "day_low", None))
            year_high = _f(getattr(fi, "year_high", None))
            year_low = _f(getattr(fi, "year_low", None))
            avg_volume = _f(getattr(fi, "three_month_average_volume", None)
                            or getattr(fi, "ten_day_average_volume", None))
        except Exception:
            pass

        # fall back to .info only if the fast path came up empty
        if (price is None or prev is None or not currency or name is None
                or day_open is None or year_high is None):
            try:
                info = t.info or {}
            except Exception:
                info = {}
            if price is None:
                price = _f(info.get("regularMarketPrice")
                           or info.get("currentPrice"))
            if prev is None:
                prev = _f(info.get("regularMarketPreviousClose")
                          or info.get("previousClose"))
            if not currency:
                currency = info.get("currency")
            if mcap is None:
                mcap = _f(info.get("marketCap"))
            if volume is None:
                volume = _f(info.get("regularMarketVolume")
                            or info.get("volume"))
            if day_open is None:
                day_open = _f(info.get("regularMarketOpen") or info.get("open"))
            if day_high is None:
                day_high = _f(info.get("regularMarketDayHigh") or info.get("dayHigh"))
            if day_low is None:
                day_low = _f(info.get("regularMarketDayLow") or info.get("dayLow"))
            if year_high is None:
                year_high = _f(info.get("fiftyTwoWeekHigh"))
            if year_low is None:
                year_low = _f(info.get("fiftyTwoWeekLow"))
            if avg_volume is None:
                avg_volume = _f(info.get("averageVolume")
                                or info.get("averageDailyVolume10Day"))
            name = info.get("shortName") or info.get("longName")

        if price is None or prev is None:
            hist = t.history(period="5d", interval="1d", auto_adjust=True,
                             timeout=10)
            if hist is not None and not hist.empty:
                closes = hist["Close"].dropna()
                if len(closes) >= 1 and price is None:
                    price = _f(closes.iloc[-1])
                if len(closes) >= 2 and prev is None:
                    prev = _f(closes.iloc[-2])
                if volume is None and "Volume" in hist:
                    volume = _f(hist["Volume"].dropna().iloc[-1]
                                if not hist["Volume"].dropna().empty else None)

        if price is None:
            return {"ok": False, "symbol": sym,
                    "error": "no price data (unknown symbol or offline)"}

        if name is None:
            name = sym

        change = change_pct = None
        if prev is not None and prev != 0:
            change = price - prev
            change_pct = (price - prev) / prev * 100.0

        return _clean({
            "ok": True,
            "symbol": sym,
            "name": str(name),
            "price": round(price, 2),
            "change": round(change, 2) if change is not None else None,
            "change_pct": change_pct,
            "currency": str(currency) if currency else "USD",
            "market_cap": mcap,
            "volume": int(volume) if volume is not None else None,
            "previous_close": round(prev, 2) if prev is not None else None,
            "open": round(day_open, 2) if day_open is not None else None,
            "day_high": round(day_high, 2) if day_high is not None else None,
            "day_low": round(day_low, 2) if day_low is not None else None,
            "year_high": round(year_high, 2) if year_high is not None else None,
            "year_low": round(year_low, 2) if year_low is not None else None,
            "avg_volume": int(avg_volume) if avg_volume is not None else None,
        })
    except Exception as exc:
        return {"ok": False, "symbol": sym, "error": str(exc)[:200]}


# range id -> ordered list of (yfinance period, interval) candidates, finest
# first. Yahoo caps intraday lookback by interval (1m: 7d, 2m-30m/90m: 60d,
# 60m/1h: 730d; daily+ is unlimited) — each range picks the finest interval
# that legally covers its window, with progressively coarser fallbacks in
# case a given symbol/exchange rejects the fine-grained request.
_RANGES: Dict[str, List[Any]] = {
    "1D":  [("1d", "1m"), ("1d", "5m"), ("5d", "30m")],
    "5D":  [("5d", "5m"), ("5d", "15m"), ("5d", "30m")],
    "1M":  [("1mo", "15m"), ("1mo", "30m"), ("1mo", "1d")],
    "6M":  [("6mo", "60m"), ("6mo", "1d")],
    "YTD": [("ytd", "60m"), ("ytd", "1d")],
    "1Y":  [("1y", "60m"), ("1y", "1d")],
    "5Y":  [("5y", "1d"), ("5y", "1wk")],
    "ALL": [("max", "1d"), ("max", "1wk"), ("max", "1mo")],
}
# ranges whose dashed reference line is the prior session's close rather
# than the first point of the window (decoupled from the interval picked)
_INTRADAY_RANGES = {"1D", "5D"}

_CHART_CACHE: Dict[Any, Any] = {}
_CHART_LOCK = threading.Lock()
_CHART_TTL = 120.0
_CHART_TTL_LIVE = 25.0   # shorter TTL for 1D/5D so "live" actually moves


def chart(symbol: Any, rng: str = "1D") -> Dict[str, Any]:
    """Price + volume time-series for one symbol over a range. Never raises.

    Returns {ok, symbol, range, intraday, times:[epoch...], close:[...],
             volume:[...], prev_close, first, last, change, change_pct,
             currency} or an ok:False error dict.
    """
    sym = str(symbol or "").strip().upper()
    rid = str(rng or "1D").strip().upper()
    if rid not in _RANGES:
        rid = "1D"
    if not sym:
        return {"ok": False, "symbol": sym, "range": rid, "error": "empty symbol"}

    intraday = rid in _INTRADAY_RANGES
    ttl = _CHART_TTL_LIVE if intraday else _CHART_TTL
    now = time.time()
    key = (sym, rid)
    with _CHART_LOCK:
        hit = _CHART_CACHE.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]

    try:
        t = yf.Ticker(sym)
        hist = None
        last_err = "no chart data (unknown symbol or offline)"
        for period, interval in _RANGES[rid]:
            try:
                candidate = t.history(period=period, interval=interval,
                                      auto_adjust=True, timeout=12)
            except Exception as exc:
                last_err = str(exc)[:200]
                continue
            if candidate is None or candidate.empty or "Close" not in candidate:
                continue
            candidate = candidate.dropna(subset=["Close"])
            if candidate.empty:
                continue
            hist = candidate
            break
        if hist is None:
            return {"ok": False, "symbol": sym, "range": rid, "error": last_err}

        closes = hist["Close"].astype(float)
        times = [float(ts.timestamp()) for ts in hist.index]
        vols = (hist["Volume"].astype(float).tolist()
                if "Volume" in hist else [None] * len(closes))

        prev_close = None
        try:
            fi = t.fast_info
            prev_close = _f(getattr(fi, "previous_close", None))
        except Exception:
            pass
        # for intraday, the dashed reference is the prior session's close;
        # for longer ranges, baseline is the first point of the window.
        first = _f(closes.iloc[0])
        last = _f(closes.iloc[-1])
        baseline = prev_close if (intraday and prev_close) else first
        change = change_pct = None
        if baseline:
            change = last - baseline
            change_pct = (last - baseline) / baseline * 100.0

        result = _clean({
            "ok": True,
            "symbol": sym,
            "range": rid,
            "intraday": intraday,
            "times": times,
            "close": [round(float(v), 2) for v in closes.to_numpy(dtype=float)],
            "volume": [int(v) if v is not None and not math.isnan(v) else None
                       for v in vols],
            "prev_close": round(prev_close, 2) if prev_close else None,
            "baseline": round(baseline, 2) if baseline else None,
            "first": first, "last": last,
            "change": change, "change_pct": change_pct,
        }, ndigits=2)

        with _CHART_LOCK:
            _CHART_CACHE[key] = (now, result)
        return result
    except Exception as exc:
        return {"ok": False, "symbol": sym, "range": rid,
                "error": str(exc)[:200]}


def movers(symbols: List[Any]) -> List[Dict[str, Any]]:
    """Concurrent quotes, preserving input order. Never raises."""
    try:
        syms = [str(s).strip().upper() for s in (symbols or [])]
        if not syms:
            return []
        with ThreadPoolExecutor(max_workers=min(8, len(syms))) as pool:
            return list(pool.map(quote, syms))
    except Exception as exc:
        return [{"ok": False, "symbol": str(s), "error": str(exc)[:200]}
                for s in (symbols or [])]


def _rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / n, min_periods=n, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / n, min_periods=n, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - 100.0 / (1.0 + rs)
    # where avg_loss == 0 (all gains) RSI is 100
    rsi = rsi.where(avg_loss != 0.0, 100.0)
    return rsi


def _indicators(close: pd.Series, have50: bool) -> Dict[str, Any]:
    sma20 = close.rolling(20).mean()
    sma50 = close.rolling(50).mean() if have50 else None
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    macd_signal = macd.ewm(span=9, adjust=False).mean()
    std20 = close.rolling(20).std()
    bb_upper = sma20 + 2.0 * std20
    bb_lower = sma20 - 2.0 * std20
    rsi14 = _rsi(close, 14)
    return {
        "series": {"sma20": sma20, "sma50": sma50},
        "latest": {
            "sma20": _f(sma20.iloc[-1]),
            "sma50": _f(sma50.iloc[-1]) if sma50 is not None else None,
            "ema12": _f(ema12.iloc[-1]),
            "ema26": _f(ema26.iloc[-1]),
            "rsi14": _f(rsi14.iloc[-1]),
            "macd": _f(macd.iloc[-1]),
            "macd_signal": _f(macd_signal.iloc[-1]),
            "bb_upper": _f(bb_upper.iloc[-1]),
            "bb_lower": _f(bb_lower.iloc[-1]),
        },
    }


def _signal(price: float, ind: Dict[str, Optional[float]],
            close: pd.Series, alt_score: float = 0.0) -> Dict[str, Any]:
    factors: List[int] = []
    reasons: List[str] = []
    score = 0

    def add(pts: int, reason: str) -> None:
        nonlocal score
        score += pts
        factors.append(pts)
        reasons.append(reason)

    rsi = ind.get("rsi14")
    if rsi is not None:
        if rsi < 30:
            add(25, "RSI oversold (%.1f)" % rsi)
        elif rsi > 70:
            add(-25, "RSI overbought (%.1f)" % rsi)

    macd, sig = ind.get("macd"), ind.get("macd_signal")
    if macd is not None and sig is not None:
        if macd > sig:
            add(20, "MACD above signal line")
        else:
            add(-20, "MACD below signal line")

    sma20 = ind.get("sma20")
    if sma20 is not None:
        if price > sma20:
            add(15, "Price above 20-day SMA")
        else:
            add(-15, "Price below 20-day SMA")

    sma50 = ind.get("sma50")
    if sma50 is not None:
        if price > sma50:
            add(10, "Price above 50-day SMA")
        else:
            add(-10, "Price below 50-day SMA")

    if len(close) >= 11:
        base = _f(close.iloc[-11])
        if base:
            mom = (price - base) / base * 100.0
            if mom > 3.0:
                add(15, "Strong 10-day momentum (+%.1f%%)" % mom)
            elif mom < -3.0:
                add(-15, "Weak 10-day momentum (%.1f%%)" % mom)

    bb_up, bb_lo = ind.get("bb_upper"), ind.get("bb_lower")
    if bb_lo is not None and price < bb_lo:
        add(15, "Price below lower Bollinger band (mean-reversion)")
    elif bb_up is not None and price > bb_up:
        add(-15, "Price above upper Bollinger band (stretched)")
        
    if alt_score > 0.8:
        add(30, "Strong bullish alternative data (News & GitHub trends)")
    elif alt_score > 0.3:
        add(15, "Leaning bullish alternative data")
    elif alt_score < -0.8:
        add(-30, "Strong bearish alternative data (News & GitHub trends)")
    elif alt_score < -0.3:
        add(-15, "Leaning bearish alternative data")

    score = max(-100, min(100, score))
    if score >= 20:
        direction = "bullish"
    elif score <= -20:
        direction = "bearish"
    else:
        direction = "neutral"

    overall = 1 if score > 0 else (-1 if score < 0 else 0)
    nonzero = [f for f in factors if f != 0]
    
    if nonzero and overall != 0:
        agree = sum(1 for f in nonzero if (f > 0) == (overall > 0))
        agreement_ratio = agree / len(nonzero)
    else:
        agreement_ratio = 0.0
        
    # If Alt Data agrees strongly with Technicals, confidence skyrockets to near 99%
    alt_agrees = (alt_score > 0 and overall > 0) or (alt_score < 0 and overall < 0)
    base_confidence = abs(score) / 100.0 + 0.15 * agreement_ratio
    
    if alt_agrees and abs(alt_score) > 0.5:
        confidence = min(0.99, base_confidence + 0.25)
    elif alt_agrees:
        confidence = min(0.95, base_confidence + 0.10)
    else:
        confidence = min(0.95, base_confidence)

    return {"direction": direction, "score": int(score),
            "confidence": round(float(confidence), 3), "reasons": reasons}


def _forecast(close: pd.Series, last_date: pd.Timestamp,
              days: int, alt_score: float = 0.0) -> Dict[str, Any]:
    h = max(1, int(days))
    c = close.dropna().to_numpy(dtype=float)
    window = c[-60:] if len(c) >= 2 else c
    log_close = np.log(window)
    x = np.arange(len(log_close), dtype=float)

    slope, intercept = np.polyfit(x, log_close, 1)
    ks = np.arange(1, h + 1, dtype=float)
    reg = np.exp(intercept + slope * (len(log_close) - 1 + ks))

    ema12 = pd.Series(c).ewm(span=12, adjust=False).mean().iloc[-1]
    rets = np.diff(np.log(c[-21:])) if len(c) >= 3 else np.array([0.0])
    drift = float(np.mean(rets)) if rets.size else 0.0
    
    # Apply alternative data momentum curve
    # alt_score operates in [-3.0, 3.0] theoretically, typically [-1.5, 1.5]
    # We add up to 2% daily drift boost based on massive alt score
    alt_drift_boost = (alt_score * 0.005) 
    drift += alt_drift_boost
    
    ema_path = float(ema12) * np.power(1.0 + drift, ks)

    ensemble = (reg + ema_path) / 2.0

    # 80% band
    band_rets = np.diff(np.log(window)) if len(window) >= 3 else np.array([0.0])
    sigma = float(np.std(band_rets)) if band_rets.size else 0.0
    
    # Narrow the spread (increase confidence) if alt score is extremely strong
    spread_multiplier = 1.28
    if abs(alt_score) > 1.0:
        spread_multiplier = 1.05
    elif abs(alt_score) > 0.5:
        spread_multiplier = 1.15
        
    spread = np.exp(spread_multiplier * sigma * np.sqrt(ks))
    upper = ensemble * spread
    lower = ensemble / spread

    dates = pd.bdate_range(start=last_date + pd.Timedelta(days=1),
                           periods=h)
    return {
        "dates": [d.strftime("%Y-%m-%d") for d in dates],
        "prices": [round(float(v), 2) for v in ensemble],
        "upper": [round(float(v), 2) for v in upper],
        "lower": [round(float(v), 2) for v in lower],
        "method": "ensemble: log-linear regression + EMA drift + alt data momentum, adaptive band",
    }


_CACHE: Dict[Any, Any] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_TTL = 300.0


def analyze(symbol: Any, days: int = 5, period: str = "6mo") -> Dict[str, Any]:
    """Full technical analysis + forecast. Never raises."""
    sym = str(symbol or "").strip().upper()
    if not sym:
        return {"ok": False, "symbol": sym, "error": "empty symbol"}

    try:
        days = max(1, int(days))
    except (TypeError, ValueError):
        days = 5

    key = (sym, str(period), days)
    now = time.time()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < _CACHE_TTL:
            return hit[1]

    result = _analyze_uncached(sym, days, period)
    if result.get("ok"):
        with _CACHE_LOCK:
            _CACHE[key] = (now, result)
    return result


def _analyze_uncached(sym: str, days: int, period: str) -> Dict[str, Any]:
    try:
        t = yf.Ticker(sym)
        hist = t.history(period=str(period), interval="1d", auto_adjust=True,
                         timeout=10)
        if hist is None or hist.empty or "Close" not in hist:
            return {"ok": False, "symbol": sym,
                    "error": "no historical data (unknown symbol or offline)"}
        hist = hist.dropna(subset=["Close"])
        n = len(hist)
        if n < 30:
            return {"ok": False, "symbol": sym,
                    "error": "not enough history (%d sessions, need 30+)" % n}

        close = hist["Close"].astype(float)
        price = float(close.iloc[-1])
        have50 = n >= 60
        
        pulse_data = market_pulse.pulse(sym)
        alt_score = pulse_data.get("overall_score", 0.0) if pulse_data.get("ok") else 0.0

        ind = _indicators(close, have50)
        latest = ind["latest"]
        signal = _signal(price, latest, close, alt_score)
        forecast = _forecast(close, hist.index[-1], days, alt_score)

        last30 = hist.iloc[-30:]
        low_col = last30["Low"] if "Low" in last30 else last30["Close"]
        high_col = last30["High"] if "High" in last30 else last30["Close"]
        levels = {"support": _f(low_col.min()), "resistance": _f(high_col.max())}

        def _series_list(s: Optional[pd.Series]) -> List[Optional[float]]:
            if s is None:
                return [None] * n
            return [(_f(v) if _f(v) is None else round(_f(v), 2))
                    for v in s.to_numpy(dtype=float)]

        chart = {
            "dates": [d.strftime("%Y-%m-%d") for d in hist.index],
            "close": [round(float(v), 2) for v in close.to_numpy(dtype=float)],
            "sma20": _series_list(ind["series"]["sma20"]),
            "sma50": _series_list(ind["series"]["sma50"]),
        }

        result = {
            "ok": True,
            "symbol": sym,
            "quote": quote(sym),
            "indicators": latest,
            "signal": signal,
            "forecast": forecast,
            "levels": levels,
            "chart": chart,
            "disclaimer": DISCLAIMER,
        }
        return _clean(result)
    except Exception as exc:
        return {"ok": False, "symbol": sym, "error": str(exc)[:200]}
