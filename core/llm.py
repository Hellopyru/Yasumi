"""Ollama client for Yasumi — chat (streaming, tool-calling) + embeddings.

Everything speaks to the local Ollama server; nothing leaves the machine
except what the *tools* deliberately fetch (web search, news, market data).
"""

from __future__ import annotations

import os
import json
from typing import Any, Dict, Generator, List, Optional

import requests

try:
    import psutil
except Exception:
    psutil = None

try:
    import json_repair
except Exception:
    json_repair = None

_perf_options_cache: Optional[Dict[str, Any]] = None


def _parse_tool_args(raw: str) -> Dict[str, Any]:
    """Parse a tool-call arguments blob a 7B model emitted as a string.

    Small models frequently produce *almost*-JSON — trailing commas, single
    quotes, unquoted keys, a stray ```json fence, or truncation. Try strict
    JSON first (fast, common case), then json_repair, so a slightly-malformed
    payload still yields a usable dict instead of silently dropping the call.
    """
    raw = (raw or "").strip()
    if not raw:
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {"value": val}
    except ValueError:
        pass
    if json_repair is not None:
        try:
            val = json_repair.loads(raw)
            if isinstance(val, dict):
                return val
            if val not in (None, "", []):
                return {"value": val}
        except Exception:
            pass
    return {"raw": raw}


def _perf_options(profile: str = "high") -> Dict[str, Any]:
    """Ollama runtime options for a power mode (low/medium/high/max).

    Delegates to core.power — the single source of truth that scales num_ctx,
    num_thread, num_gpu, num_predict and num_batch so a higher power mode
    genuinely loads a bigger, harder-working model. Legacy device-profile
    names (light/performance/corsa) are accepted and mapped onto the scale.
    """
    global _perf_options_cache
    if _perf_options_cache is None:
        _perf_options_cache = {}
    from core import power
    mode = power.normalize(profile)
    if mode not in _perf_options_cache:
        _perf_options_cache[mode] = power.runtime_options(mode)
    return _perf_options_cache[mode]


class LLMClient:
    def __init__(self, base_url: str, model: str, embed_model: str,
                 temperature: float = 0.6, keep_alive: str = "30m",
                 tool_temperature: float = 0.3, device_profile: str = "performance") -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.embed_model = embed_model
        self.temperature = temperature
        self.device_profile = device_profile
        # A high temperature is great for conversational warmth but hostile
        # to structured tool calling — a 7B model at temp 1.5 will not hold
        # rigid JSON tool-call syntax. So any pass where tools are offered
        # runs at this much cooler temperature; pure-generation passes keep
        # the expressive `temperature` above.
        self.tool_temperature = tool_temperature
        # Ollama unloads an idle model from memory by default (~5 min),
        # so the next reply pays a multi-second reload. keep_alive pins it
        # in memory between messages — the single biggest real latency win
        # available for a local model; it does not change output quality.
        self.keep_alive = keep_alive

    def available(self) -> bool:
        try:
            r = requests.get(self.base_url + "/api/tags", timeout=2)
            return r.ok
        except requests.RequestException:
            return False

    def models(self) -> List[str]:
        try:
            r = requests.get(self.base_url + "/api/tags", timeout=3)
            r.raise_for_status()
            return [m.get("name", "") for m in r.json().get("models", [])]
        except requests.RequestException:
            return []

    def chat(self, messages: List[Dict[str, Any]],
             tools: Optional[List[Dict[str, Any]]] = None,
             temperature: Optional[float] = None,
             num_predict: Optional[int] = None,
             ) -> Generator[Dict[str, Any], None, None]:
        """Stream a chat completion.

        Yields events:
          {"type": "token", "text": str}                       — content delta
          {"type": "tool_calls", "calls": [{"name", "arguments"}]}
          {"type": "done", "text": full_text}
          {"type": "error", "message": str}

        `temperature`, if given, overrides the default. This lets a
        conversational turn stay warm even while the tool schemas are still in
        the prompt — we keep the schemas present on EVERY turn so the big
        prompt prefix stays cached (dropping them creates a second prefix that
        evicts the cached one and forces a ~20s cold re-prefill), and use the
        override to get expressive replies for small talk anyway.
        """
        # tools offered → cool, deterministic pass for clean tool calls;
        # no tools → expressive pass for natural conversation. An explicit
        # override wins over both.
        if temperature is not None:
            temp = temperature
        else:
            temp = self.tool_temperature if tools else self.temperature
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "keep_alive": self.keep_alive,
            "options": dict(_perf_options(self.device_profile), temperature=temp),
        }
        # per-turn output budget (core/outsize.py) — sized to THIS prompt, so a
        # one-line answer can't ramble and a code file can't be truncated
        if num_predict is not None:
            payload["options"]["num_predict"] = int(num_predict)
        if tools:
            payload["tools"] = tools

        full: List[str] = []
        tool_calls: List[Dict[str, Any]] = []
        try:
            with requests.post(self.base_url + "/api/chat", json=payload,
                               stream=True, timeout=300) as r:
                r.raise_for_status()
                for line in r.iter_lines():
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line)
                    except ValueError:
                        continue
                    msg = chunk.get("message") or {}
                    for tc in msg.get("tool_calls") or []:
                        fn = tc.get("function") or {}
                        args = fn.get("arguments") or {}
                        if isinstance(args, str):
                            args = _parse_tool_args(args)
                        elif not isinstance(args, dict):
                            args = {"raw": args}
                        tool_calls.append({"name": fn.get("name", ""),
                                           "arguments": args})
                    text = msg.get("content") or ""
                    if text:
                        full.append(text)
                        yield {"type": "token", "text": text}
                    if chunk.get("done"):
                        break
        except requests.RequestException as exc:
            detail = ""
            resp = getattr(exc, "response", None)
            if resp is not None:
                try:
                    detail = (resp.json().get("error") or "").strip()
                except Exception:
                    detail = (resp.text or "")[:200].strip()
            msg = "Engine unreachable: %s" % exc
            if detail:
                msg += " — %s" % detail
            yield {"type": "error", "message": msg}
            return

        if tool_calls:
            yield {"type": "tool_calls", "calls": tool_calls}
        yield {"type": "done", "text": "".join(full)}

    def complete(self, messages: List[Dict[str, Any]],
                 temperature: float = 0.2,
                 num_predict: Optional[int] = None) -> str:
        """Non-streaming completion (used for memory extraction, titles…).

        `num_predict` caps how many tokens this call may generate. Ollama
        serves one request to a model at a time, so an uncapped background
        completion (fact extraction, a title) can hold the slot for tens of
        seconds and block the user's next turn behind it — capping bounds that
        worst-case stall. None = unbounded (the model's own stop)."""
        options = dict(_perf_options(self.device_profile), temperature=temperature)
        if num_predict is not None:
            options["num_predict"] = int(num_predict)
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": options,
        }
        try:
            r = requests.post(self.base_url + "/api/chat", json=payload,
                              timeout=120)
            r.raise_for_status()
            return (r.json().get("message") or {}).get("content", "").strip()
        except requests.RequestException:
            return ""

    def embed(self, text: str) -> List[float]:
        try:
            r = requests.post(self.base_url + "/api/embeddings",
                              json={"model": self.embed_model, "prompt": text},
                              timeout=30)
            r.raise_for_status()
            return r.json().get("embedding", [])
        except requests.RequestException:
            return []


