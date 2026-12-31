"""Yasumi's server — FastAPI app serving the HUD and the /api/* endpoints."""

from __future__ import annotations

import asyncio
import copy
import json
import os
import sys
from typing import Any, Dict, Optional

import yaml  # type: ignore[import-untyped]
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import (FileResponse, JSONResponse, StreamingResponse)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import threading

from core import confirm, news, permissions, stats, trade
from core.doctor import quick_report
from core.history import HistoryStore
from core.llm import LLMClient
from core.memory import MemoryStore
from core.neural import NeuralEngine
from core.tools import Registry, build_default_registry
from core.yasumi import YasumiCore

if getattr(sys, 'frozen', False):
    ROOT = sys._MEIPASS  # type: ignore[attr-defined]
    USER_DIR = os.path.expanduser("~/Library/Application Support/Yasumi")
    os.makedirs(USER_DIR, exist_ok=True)
    CONFIG_PATH = os.path.join(USER_DIR, "config.yaml")
    DATA_DIR = os.path.join(USER_DIR, "data")
    os.makedirs(DATA_DIR, exist_ok=True)
else:
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    CONFIG_PATH = os.path.join(ROOT, "config.yaml")
    DATA_DIR = os.path.join(ROOT, "data")

UI_DIR = os.path.join(ROOT, "ui")

VERSION = "1.0.0"


def load_config() -> Dict[str, Any]:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def save_config(cfg: Dict[str, Any]) -> None:
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f, sort_keys=False, allow_unicode=True)


config = load_config()
# engine.provider selects the backend: ollama (default) | local (in-process
# GGUF) | none (deterministic core, no model) | auto. Ollama is now OPTIONAL
# — an unreachable/absent engine degrades instead of breaking startup.
# See core/engine.py; the no-model brain lives in core/nolm.py.
_provider = str(config.get("engine", {}).get("provider") or "ollama").lower()
if _provider in ("local", "none", "auto"):
    from core import engine as _engine
    llm, _engine_note = _engine.build(config)
    print("[engine] " + _engine_note, flush=True)
else:
    _engine_note = "ollama: " + str(config["engine"].get("model"))
    llm = LLMClient(
        base_url=config["engine"]["base_url"],
        model=config["engine"]["model"],
        embed_model=config["engine"]["embed_model"],
        temperature=float(config["engine"].get("temperature", 0.6)),
        keep_alive=str(config["engine"].get("keep_alive", "30m")),
        tool_temperature=float(config["engine"].get("tool_temperature", 0.3)),
        # power mode (low/medium/high/max) is the single dial that sizes the
        # model's context/threads/generation — see core/power.py. Falls back to
        # a legacy device.profile only if neural.power is unset.
        device_profile=(config.get("neural", {}).get("power")
                        or config.get("device", {}).get("profile", "high"))
    )
fast_llm = llm if _provider in ("local", "none", "auto") else LLMClient(
    base_url=config["engine"]["base_url"],
    model=config["fast_engine"]["model"],
    embed_model=config["engine"]["embed_model"],
    temperature=float(config["fast_engine"].get("temperature", 0.9)),
    # keep_alive must be FINITE. An infinite (-1) pin meant a runner could
    # never be evicted, so every options change stranded the previous one
    # permanently — that was the llama-server leak.
    keep_alive=str(config["engine"].get("keep_alive", "30m")),
    tool_temperature=0.1,
    # MUST match the main engine's power mode. When these differed (main
    # followed neural.power, this one the legacy device.profile) the same
    # model was loaded at two different context sizes, so Ollama ran TWO
    # 7B runners (~4.7 GB each) instead of sharing one.
    device_profile=(config.get("neural", {}).get("power")
                    or config.get("device", {}).get("profile", "high"))
)
history = HistoryStore(os.path.join(DATA_DIR, "sessions"))
memory = MemoryStore(llm, os.path.join(DATA_DIR, "memory", "memories.json"))
tools: Registry = build_default_registry(
    trade=trade, news=news, stats=stats, history=history,
    config=config, llm=llm
)
neural = NeuralEngine(config, llm, DATA_DIR)

# self-correction / mistake-learning engine. Degrades gracefully: if its
# store can't open, YasumiCore falls back to the original narration guards.
try:
    from core.reflection import (ReflectionEngine, ReflectionStore,
                                  NarrationClassifier)
    from core.yasumi import _build_verify_rules, _typo_tolerant_search
    _refl_store = ReflectionStore(
        os.path.join(DATA_DIR, "reflection", "lessons.db"), llm)
    _refl_classifier = NarrationClassifier(
        llm, _refl_store,
        os.path.join(DATA_DIR, "reflection", "narration_mlp.npz"))
    reflection = ReflectionEngine(
        llm, _refl_store, rules=_build_verify_rules(),
        search=_typo_tolerant_search, classifier=_refl_classifier)
except Exception as _refl_exc:  # never block startup on the reflection layer
    print("[Yasumi] reflection engine unavailable: %s" % _refl_exc)
    reflection = None

# knowledge core — remembers understood-correct answers and recalls them on a
# repeat question so Yasumi builds on itself. Degrades gracefully.
try:
    from core.knowledge import KnowledgeCore
    knowledge = KnowledgeCore(
        os.path.join(DATA_DIR, "knowledge", "knowledge.db"), llm)
except Exception as _know_exc:
    print("[Yasumi] knowledge core unavailable: %s" % _know_exc)
    knowledge = None

core_ai = YasumiCore(
    config, llm, tools, memory, history,
    neural=neural, fast_llm=fast_llm, reflection=reflection,
    knowledge=knowledge
)

# first run only: train the typing predictor on the entire existing chat
# history, off the request path (afterwards it learns online per message)
threading.Thread(target=neural.bootstrap_from_history,
                 args=(os.path.join(DATA_DIR, "sessions"),),
                 daemon=True).start()


def _warm_model() -> None:
    """Pre-load the engines into memory at startup so the FIRST user message
    doesn't pay the multi-second cold model load. keep_alive then pins them.
    The fast engine (light/conversational turns — the 'no time' path) is
    warmed first so quick replies are instant even before the big model
    finishes loading. Best-effort: retries while Ollama comes up, then gives
    up quietly."""
    import time as _t
    ping = [{"role": "user", "content": "hi"}]
    for client in (fast_llm, llm):
        for _ in range(6):
            try:
                if client.available():
                    client.complete(ping, temperature=0.0)
                    break
            except Exception:
                pass
            _t.sleep(5)
    # the model is now loaded; also prime Ollama's KV prefix cache for the
    # invariant static-system + tool-schema head (~2.4k tokens) so the user's
    # FIRST real tool-bearing turn isn't an ~11s cold prefill either. keep_alive
    # then holds both the model AND this cached prefix hot between messages.
    try:
        core_ai.prewarm_prompt_cache()
    except Exception:
        pass


threading.Thread(target=_warm_model, daemon=True).start()


def _preflight_at_boot() -> None:
    """Print the runnability verdict once at startup. A model that is missing
    or too big for this machine is reported here, in words, rather than as an
    opaque HTTP 400 on the user's first message."""
    try:
        from core import preflight as _pf
        rep = _pf.check(config, force=True)
        print("[preflight] " + rep.summary(), flush=True)
    except Exception:
        pass


threading.Thread(target=_preflight_at_boot, daemon=True).start()

# background pruner: every 6h, delete one-off n-grams (typos, one-time
# phrasings) older than 7 days so the predictor DB never bloats with noise
_prune_stop = threading.Event()


def _prune_worker() -> None:
    # first sweep shortly after startup, then on a slow cadence
    while not _prune_stop.wait(120):
        try:
            neural.prune(days=7)
        except Exception:
            pass
        _prune_stop.wait(6 * 3600)


threading.Thread(target=_prune_worker, daemon=True).start()

def _reap_stranded_runners() -> None:
    """Kill llama-server processes Ollama stranded but never reclaimed.

    Measured impact: with 15 of these alive the machine sat at ~21% free
    memory and benchmark latency spiked to 12.7x its median (55s on a 4.3s
    task) from swapping. Reaping them restored a 1.2x spread. Only tiny-RSS
    processes are touched — the live runner holds GBs and is left alone, and
    Ollama respawns anything it still needs on demand.
    """
    import subprocess as _sp
    while not _prune_stop.wait(1800):
        try:
            out = _sp.run(["ps", "-eo", "pid,rss,comm"],
                          capture_output=True, text=True, timeout=10).stdout
            for line in out.splitlines():
                parts = line.split(None, 2)
                if len(parts) < 3 or "llama-server" not in parts[2]:
                    continue
                try:
                    pid, rss = int(parts[0]), int(parts[1])
                except ValueError:
                    continue
                if rss < 150_000:              # KB — a stranded shell
                    try:
                        os.kill(pid, 9)
                    except Exception:
                        pass
        except Exception:
            pass


threading.Thread(target=_reap_stranded_runners, daemon=True).start()


app = FastAPI(title="Yasumi", version=VERSION)
app.mount("/static", StaticFiles(directory=UI_DIR), name="static")

# fire every permission prompt we can once at startup, off the request
# path — a dialog only appears while a decision is still pending, so this
# is a harmless no-op on every run after the user has answered once.
threading.Thread(target=permissions.request_all, daemon=True).start()


@app.on_event("shutdown")
def _on_shutdown() -> None:
    """Flush and close DB handles cleanly (fires via run.py graceful stop)."""
    _prune_stop.set()
    try:
        neural.predictor.store.close()
    except Exception:
        pass
    try:
        history.close()
    except Exception:
        pass
    try:
        if reflection is not None:
            reflection.store.close()
    except Exception:
        pass


@app.get("/")
def index() -> FileResponse:
    return FileResponse(os.path.join(UI_DIR, "index.html"))


class ChatIn(BaseModel):
    message: str
    session_id: Optional[str] = None


@app.post("/api/chat")
def chat(body: ChatIn) -> StreamingResponse:
    session_id = body.session_id
    if not session_id or history.get(session_id) is None:
        session_id = history.create_session()["id"]
    neural.learn(body.message)

    def event_stream():
        yield json.dumps({"type": "session", "session_id": session_id}) + "\n"
        for ev in core_ai.respond(session_id, body.message):
            yield json.dumps(ev, ensure_ascii=False) + "\n"

    return StreamingResponse(event_stream(), media_type="application/x-ndjson")


@app.get("/api/status")
def status() -> Dict[str, Any]:
    return {
        "name": config["assistant"]["name"],
        "tagline": config["assistant"]["tagline"],
        "version": VERSION,
        "engine_online": llm.available(),
        "model": llm.model,
        "engine_backend": _engine_note,
        "capabilities": config["capabilities"],
    }


@app.get("/api/preflight")
def preflight_report() -> Dict[str, Any]:
    """Can this machine actually run the configured models, right now?
    Surfaces RAM-fit and not-installed problems as plain sentences instead
    of letting the engine fail later with an opaque HTTP 400."""
    from core import preflight as _pf
    rep = _pf.check(config)
    return {"ok": rep.ok, "summary": rep.summary(),
            "fatal": rep.fatal, "warn": rep.warn, "facts": rep.facts}


@app.get("/api/doctor")
def doctor() -> Dict[str, Any]:
    """Dependency health: Homebrew, Ollama binary, engine, models."""
    return quick_report(config)


@app.get("/api/permissions")
def permissions_status() -> Dict[str, Any]:
    return permissions.check()


@app.post("/api/permissions/grant")
def permissions_grant() -> Dict[str, Any]:
    """Fire every Allow/Deny prompt we can trigger programmatically."""
    return permissions.request_all()


@app.post("/api/permissions/open")
def permissions_open(body: Dict[str, Any]) -> Dict[str, Any]:
    return {"opened": permissions.open_pane(str(body.get("pane") or ""))}


@app.post("/api/permissions/confirm")
def permissions_confirm(body: Dict[str, Any]) -> Dict[str, Any]:
    """Release a paused shell command after the user clicks Allow/Deny.

    The blocked turn (core/yasumi.py) is waiting on this token; resolving it
    either lets the command run or cancels it. See core/confirm.py.
    """
    token = str(body.get("token") or "")
    allow = bool(body.get("allow"))
    ok = confirm.CONFIRMATIONS.resolve(token, allow)
    return {"ok": ok}


@app.get("/api/neural/predict")
def neural_predict(text: str = "") -> Dict[str, Any]:
    return {"completion": neural.predict(text)}


@app.get("/api/neural/status")
def neural_status() -> Dict[str, Any]:
    return neural.status()


@app.get("/api/neural/suggest_next")
def neural_suggest_next(session_id: str) -> Dict[str, Any]:
    """Uses the LLM and the user's neural profile to predict
    the exact next prompt.
    """
    try:
        prediction = core_ai.predict_next_prompt(session_id)
        return {"suggestion": prediction}
    except Exception:
        return {"suggestion": ""}


@app.get("/api/stats")
def system_stats() -> Dict[str, Any]:
    return stats.snapshot()


@app.websocket("/ws/telemetry")
async def ws_telemetry(ws: WebSocket) -> None:
    """Stream system telemetry over a persistent socket instead of the UI
    re-polling /api/stats every 2s (one connection, no repeated TCP setup).
    snapshot() runs in a threadpool so psutil/GPU probes never block the
    event loop."""
    await ws.accept()
    interval = float(config["ui"].get("stats_poll_seconds", 2) or 2)
    try:
        while True:
            snap = await run_in_threadpool(stats.snapshot)
            await ws.send_json(snap)
            await asyncio.sleep(interval)
    except WebSocketDisconnect:
        return
    except Exception:
        try:
            await ws.close()
        except Exception:
            pass


@app.get("/api/trade/analyze")
def trade_analyze(symbol: str) -> JSONResponse:
    return JSONResponse(trade.analyze(
        symbol.strip().upper(),
        days=int(config["trade"]["forecast_days"]),
        period=str(config["trade"]["history_period"])
    ))


@app.get("/api/trade/quote")
def trade_quote(symbol: str) -> JSONResponse:
    """Uncached, always-fresh single quote — for live header/ticker polling
    without waiting on analyze()'s 5-minute cache."""
    return JSONResponse(trade.quote(symbol.strip().upper()))


@app.get("/api/trade/chart")
def trade_chart(symbol: str, range: str = "1D") -> JSONResponse:
    return JSONResponse(trade.chart(symbol.strip().upper(), rng=range))


@app.get("/api/trade/watchlist")
def trade_watchlist() -> JSONResponse:
    return JSONResponse(trade.movers(list(config["trade"]["default_symbols"])))


@app.get("/api/news")
def get_news(source: Optional[str] = None,
             force: bool = False) -> JSONResponse:
    return JSONResponse(news.fetch(
        source=source,
        limit=int(config["news"]["per_source_limit"]),
        ttl_minutes=int(config["news"]["refresh_minutes"]),
        force=force,
    ))


@app.get("/api/news/sources")
def news_sources() -> JSONResponse:
    return JSONResponse(news.sources())


@app.get("/api/history")
def list_history() -> JSONResponse:
    return JSONResponse(history.list_sessions())


@app.get("/api/history/{session_id}")
def get_session(session_id: str) -> JSONResponse:
    session = history.get(session_id)
    if session is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse(session)


@app.delete("/api/history/{session_id}")
def delete_session(session_id: str) -> Dict[str, Any]:
    return {"deleted": history.delete(session_id)}


@app.delete("/api/history")
def clear_history() -> Dict[str, Any]:
    return {"deleted": history.clear_all()}


@app.get("/api/crypto/status")
def get_crypto_status() -> Dict[str, Any]:
    from core import crypto
    return {"ready": crypto.is_ready()}

@app.post("/api/crypto/unlock")
def unlock_crypto(payload: Dict[str, Any]) -> Dict[str, Any]:
    password = payload.get("password")
    if not password:
        return {"error": "No password provided"}
    from core import crypto
    crypto.set_master_password(password)
    memory._load()
    return {"ready": True}

@app.get("/api/config")
def get_config() -> Dict[str, Any]:
    return copy.deepcopy(config)


@app.post("/api/config")
def update_config(patch: Dict[str, Any]) -> Dict[str, Any]:
    def deep_merge(dst: Dict[str, Any], src: Dict[str, Any]) -> None:
        for k, v in src.items():
            if isinstance(v, dict) and isinstance(dst.get(k), dict):
                deep_merge(dst[k], v)
            else:
                dst[k] = v

    deep_merge(config, patch)
    save_config(config)
    llm.model = config["engine"]["model"]
    llm.temperature = float(config["engine"].get("temperature", 0.6))
    llm.tool_temperature = float(config["engine"].get("tool_temperature", 0.3))
    llm.base_url = config["engine"]["base_url"].rstrip("/")
    llm.embed_model = config["engine"]["embed_model"]
    llm.keep_alive = str(config["engine"].get("keep_alive", "30m"))
    # power mode changes take effect immediately. BOTH engines must move
    # together — if they diverge, the same model gets loaded at two context
    # sizes and Ollama runs two full-size runners instead of sharing one.
    _pw = (config.get("neural", {}).get("power")
           or config.get("device", {}).get("profile", "high"))
    llm.device_profile = _pw
    fast_llm.device_profile = _pw
    fast_llm.keep_alive = llm.keep_alive
    return {"ok": True, "config": copy.deepcopy(config)}


@app.get("/api/config/models")
def list_models() -> Dict[str, Any]:
    return {"models": llm.models()}


@app.get("/api/memory")
def list_memory() -> JSONResponse:
    return JSONResponse(memory.all())


@app.delete("/api/memory/{memory_id}")
def forget(memory_id: str) -> Dict[str, Any]:
    return {"deleted": memory.forget(memory_id)}


@app.delete("/api/memory")
def clear_memory() -> Dict[str, Any]:
    return {"deleted": memory.clear()}
