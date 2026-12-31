"""Pluggable inference backends — Ollama becomes one option, not a hard dep.

    engine.provider: ollama   talk to the Ollama daemon (default, unchanged)
                     local    load a GGUF in-process via llama-cpp-python
                     none     no language model at all — core/nolm.py answers
                     auto     ollama if reachable, else local, else none

Every backend exposes the SAME surface the rest of Yasumi already calls, so
nothing downstream changes:

    .available() -> bool
    .chat(messages, tools=None, temperature=None, num_predict=None) -> gen
    .complete(messages, temperature=None, num_predict=None) -> str
    .model / .base_url / .keep_alive / .embed_model  (attributes)

A note on "no LLM": a model is trained weights, not code, so `none` cannot
answer open-ended questions. It answers what is *computable or quotable* and
says so plainly otherwise — see core/nolm.py.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Generator, List, Optional

from core.llm import LLMClient


class NoLMBackend:
    """Deterministic backend. Never contacts a model; never invents text."""

    def __init__(self, embed_model: str = "") -> None:
        self.model = "none (deterministic core)"
        self.base_url = ""
        self.embed_model = embed_model
        self.keep_alive = "0"
        self.temperature = 0.0
        self.tool_temperature = 0.0
        self.device_profile = None

    def available(self) -> bool:
        return True                      # always up: it is pure local logic

    def models(self) -> List[str]:
        return []

    # Yasumi injects context/nudges as role="user" messages (device
    # awareness, guards, plans). Those are scaffolding, NOT the question —
    # answering them produced a device report for "write me a poem".
    _SCAFFOLD = (
        "live device context", "system check", "origin check",
        "deliberation plan", "things you have learned", "search results for",
        "recalled a prior", "answer the user's question using only",
    )

    @classmethod
    def _last_user(cls, messages: List[Dict[str, Any]]) -> str:
        for m in reversed(messages or []):
            if m.get("role") != "user":
                continue
            content = str(m.get("content") or "").strip()
            if not content:
                continue
            head = content[:60].lower()
            if any(head.startswith(s) for s in cls._SCAFFOLD):
                continue          # injected context, keep looking
            return content
        return ""

    @staticmethod
    def _tool_outputs(messages: List[Dict[str, Any]]) -> List[str]:
        return [str(m.get("content") or "") for m in (messages or [])
                if m.get("role") == "tool" and m.get("content")]

    def _reply(self, messages: List[Dict[str, Any]]) -> str:
        import re as _re
        from core import nolm
        text = self._last_user(messages) or nolm.turn_question()

        if text:
            hit = nolm.answer(text)
            if hit is not None:
                return ("%s\n\n— quoted from %s" % (hit.text, hit.source)
                        if hit.source else hit.text)

        # On the confirmation round the real question is no longer in the
        # message list, but the TOOL RESULTS are — and a tool result is
        # deterministic ground truth. Quote from it rather than claiming
        # ignorance about work that has already been done.
        outputs = self._tool_outputs(messages)
        if outputs:
            blob = outputs[-1]
            q = text
            if not q:
                m = _re.search(r"Search results for '([^']+)'", blob)
                if m:
                    q = m.group(1)
            if q:
                hit = nolm.answer_from_blob(q, blob)
                if hit is not None:
                    return ("%s\n\n— quoted from %s" % (hit.text, hit.source)
                            if hit.source else hit.text)
            # relay the tool's own output verbatim — it is already the answer
            return blob.strip()[:1200]

        return ("I don't have a language model loaded, so I can't compose "
                "an answer to that. I can still do exact maths, control "
                "this device, tell you its status, and quote answers I "
                "find on the web. Start Ollama (or set engine.provider) "
                "to enable full conversation.")

    def chat(self, messages: List[Dict[str, Any]],
             tools: Optional[List[Dict[str, Any]]] = None,
             temperature: Optional[float] = None,
             num_predict: Optional[int] = None,
             ) -> Generator[Dict[str, Any], None, None]:
        """Same event stream as the real backends, so the turn loop is
        untouched. Emits no tool_calls — the deterministic routers in
        core/yasumi.py already handle commands before this is reached."""
        text = self._reply(messages)
        yield {"type": "token", "text": text}
        yield {"type": "done", "text": text}

    def complete(self, messages: List[Dict[str, Any]],
                 temperature: Optional[float] = None,
                 num_predict: Optional[int] = None) -> str:
        return self._reply(messages)

    def embed(self, text: str) -> List[float]:
        return []                        # no embeddings without a model


class LlamaCppBackend:
    """In-process GGUF inference — no daemon. Requires llama-cpp-python and a
    .gguf file (engine.model_path, or YASUMI_GGUF). Constructing this raises
    if either is missing; `build()` catches that and falls back."""

    def __init__(self, model_path: str, n_ctx: int = 8192,
                 embed_model: str = "") -> None:
        from llama_cpp import Llama          # raises if not installed
        if not model_path or not os.path.exists(model_path):
            raise FileNotFoundError("GGUF not found: %r" % model_path)
        self._llm = Llama(model_path=model_path, n_ctx=n_ctx,
                          n_gpu_layers=-1, verbose=False)
        self.model = os.path.basename(model_path)
        self.base_url = "in-process"
        self.embed_model = embed_model
        self.keep_alive = "-1"
        self.temperature = 0.7
        self.tool_temperature = 0.1
        self.device_profile = None

    def available(self) -> bool:
        return True

    def models(self) -> List[str]:
        return [self.model]

    def chat(self, messages: List[Dict[str, Any]],
             tools: Optional[List[Dict[str, Any]]] = None,
             temperature: Optional[float] = None,
             num_predict: Optional[int] = None,
             ) -> Generator[Dict[str, Any], None, None]:
        temp = self.tool_temperature if tools else self.temperature
        if temperature is not None:
            temp = temperature
        full: List[str] = []
        try:
            stream = self._llm.create_chat_completion(
                messages=messages, temperature=temp, stream=True,
                max_tokens=(None if not num_predict or num_predict < 0
                            else int(num_predict)))
            for chunk in stream:
                piece = ((chunk.get("choices") or [{}])[0]
                         .get("delta", {}).get("content") or "")
                if piece:
                    full.append(piece)
                    yield {"type": "token", "text": piece}
        except Exception as exc:
            yield {"type": "error", "message": "Local model failed: %s" % exc}
            return
        yield {"type": "done", "text": "".join(full)}

    def complete(self, messages: List[Dict[str, Any]],
                 temperature: Optional[float] = None,
                 num_predict: Optional[int] = None) -> str:
        out: List[str] = []
        for ev in self.chat(messages, temperature=temperature,
                            num_predict=num_predict):
            if ev.get("type") == "token":
                out.append(ev["text"])
        return "".join(out).strip()

    def embed(self, text: str) -> List[float]:
        try:
            return list(self._llm.embed(text))
        except Exception:
            return []


def build(config: Dict[str, Any]) -> "tuple[Any, str]":
    """Return (backend, human note). Never raises: an unusable backend
    degrades to the next option and finally to the deterministic core, so
    Yasumi always starts."""
    eng = (config or {}).get("engine") or {}
    provider = str(eng.get("provider") or "ollama").strip().lower()
    embed_model = str(eng.get("embed_model") or "")

    def _ollama() -> Optional[LLMClient]:
        try:
            c = LLMClient(
                base_url=eng.get("base_url", "http://127.0.0.1:11434"),
                model=eng.get("model", ""),
                embed_model=embed_model,
                temperature=float(eng.get("temperature", 0.6)),
                keep_alive=str(eng.get("keep_alive", "30m")),
                tool_temperature=float(eng.get("tool_temperature", 0.3)))
            return c
        except Exception:
            return None

    def _local() -> Optional[LlamaCppBackend]:
        path = str(eng.get("model_path") or os.environ.get("YASUMI_GGUF", ""))
        try:
            return LlamaCppBackend(
                path, n_ctx=int(eng.get("num_ctx", 8192) or 8192),
                embed_model=embed_model)
        except Exception:
            return None

    if provider == "none":
        return NoLMBackend(embed_model), "no language model (deterministic core)"

    if provider == "local":
        b = _local()
        if b:
            return b, "in-process GGUF: %s" % b.model
        return (NoLMBackend(embed_model),
                "local GGUF unavailable (need llama-cpp-python + "
                "engine.model_path) — falling back to the deterministic core")

    if provider == "auto":
        c = _ollama()
        if c and c.available():
            return c, "ollama: %s" % c.model
        b = _local()
        if b:
            return b, "in-process GGUF: %s" % b.model
        return (NoLMBackend(embed_model),
                "no engine reachable — running on the deterministic core")


    # default / explicit "ollama": keep the current behaviour exactly
    c = _ollama()
    if c:
        return c, "ollama: %s" % c.model
    return NoLMBackend(embed_model), "ollama daemon not reachable"
