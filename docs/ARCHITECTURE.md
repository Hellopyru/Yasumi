# Yasumi Architecture

Yasumi is a local-first AI assistant designed to make small on-device models (such as 7B local LLMs via Ollama or `llama-cpp-python`) behave reliably as tool-using desktop operators.

## System Overview

```
┌────────────────────────────────────────────────────────────────┐
│ Desktop HUD (ui/index.html + vanilla JS) in pywebview / browser│
│   HOME · TRADE · EVENTS · HISTORY · CONFIG · /ws/telemetry     │
└───────────────────────────────┬────────────────────────────────┘
                                │ HTTP NDJSON stream + WebSocket
                                ▼
┌────────────────────────────────────────────────────────────────┐
│ FastAPI Backend (server/app.py, 127.0.0.1:8842)                │
│   Session History · Memory · Telemetry · Confirmation API      │
└───────────────────────────────┬────────────────────────────────┘
                                │
                                ▼
┌────────────────────────────────────────────────────────────────┐
│ YasumiCore (core/yasumi.py)                                    │
│  1. Deterministic fast paths (mathkit, player, jokes, appnav)  │
│  2. Semantic dispatch & tool scoping (dispatch, ai_router)     │
│  3. Knowledge recall & memory attention (knowledge, attention) │
│  4. Cognitive DAG planning (cognition, neural)                 │
│  5. Tool repair, confirmation gate & parallel read-only calls  │
│  6. Reflection self-correction loop (reflection)               │
└───────────────────────────────┬────────────────────────────────┘
                                │
        ┌───────────────────────┼───────────────────────┐
        ▼                       ▼                       ▼
  Inference Engines       Tool Registry           Local Storage
  - Ollama (core/llm.py)  - core/tools.py         - SQLite history/lessons
  - Local GGUF / NoLM     - core/autonomous_agent - Encrypted memories
    (core/engine.py,      - core/mathkit.py       - N-gram predictor DB
     core/nolm.py)        - core/player.py        - BM25 local RAG
  - Native AI (core/native_ai/)
```

## Core Subsystems

### 1. Pluggable Inference & Graceful Degradation
- **`core/llm.py`**: Ollama HTTP client with separate expressive and cool tool-calling temperatures, KV prefix cache preservation, and bounded `keep_alive`.
- **`core/engine.py` & `core/nolm.py`**: Supports `ollama`, `local` (in-process GGUF), `none` (model-free deterministic assistant), and `auto` fallback so Yasumi remains usable even without an LLM server.
- **`core/native_ai/`**: Optional native orchestrator managing VRAM via LRU eviction (`memory_manager.py`) across SLM routing, MoE reasoning, ModernBERT embeddings, VLM vision, MobileSAM segmentation, and GBNF grammar compilation.

### 2. Deterministic Routing & Symbolic Safety
- **`core/mathkit.py`**: Safe AST arithmetic evaluator (no `eval()`) with human-notation normalization (`2(3+4)`, `15% of 240`, `5!`, unicode operators) and bounded SymPy symbolic solving.
- **`core/dispatch.py` & `core/semantics.py`**: Separates interrogative queries (`"who plays..."`) from imperative actions (`"play..."`), decomposes compound prompts, and scopes tool schemas per branch to keep prompt prefixes compact.
- **`core/cognition.py`**: Decomposes multi-step prompts into an acyclic dependency DAG with topological scheduling.

### 3. Memory, Attention, and Self-Correction
- **`core/attention.py`**: Unit-normalized scaled dot-product retrieval attention and a lightweight gradient-descent relevance gate.
- **`core/reflection.py`**: Detects tool-narration failures (claiming success over a failed tool, emitting code fences instead of running a tool, or skipping required tools) and triggers bounded corrective rounds while storing distilled lessons.
- **`core/knowledge.py` & `core/memory.py`**: Persistent SQLite/JSON recall stores with optional Fernet encryption (`core/crypto.py`) backed by PBKDF2-HMAC-SHA256 and a per-installation random salt.

### 4. Execution Guardrails
- **`core/confirm.py`**: Interactive Allow/Deny pause gate for shell commands, file writes, C++/Python execution, autonomous multi-step runs, and unattended email/SMS sending.
- **`core/autonomous_agent.py`**: Screens every proposed Unix/PowerShell step against a destructive-command blocklist before execution.
- **`core/tools.py`**: Restricts `write_file` to the dedicated `workspace/` jail and enforces file-size limits.
