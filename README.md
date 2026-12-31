# Yasumi

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![CI](https://github.com/Hellopyru/Yasumi/actions/workflows/ci.yml/badge.svg)](https://github.com/Hellopyru/Yasumi/actions/workflows/ci.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/Hellopyru/Yasumi/badge)](https://scorecard.dev/viewer/?uri=github.com/Hellopyru/Yasumi)

A local-first, privacy-preserving on-device AI assistant built on FastAPI, pluggable local LLM backends ([Ollama](https://ollama.com), in-process GGUF, Native AI Orchestrator, or model-free deterministic mode), and a zero-build desktop HUD.

Yasumi understands plain language, operates local applications with explicit confirmation gates, evaluates arithmetic and symbolic math deterministically, researches the web, monitors markets and news feeds, and learns over time — keeping your data on your machine except when a tool explicitly fetches web, news, or market data.

## Highlights

- **Deterministic reliability for small local models**: Exact math (`core/mathkit.py`), intent dispatch (`core/dispatch.py`), tool-call argument repair (`core/toolfix.py`), and reflection-based self-correction (`core/reflection.py`) eliminate common 7B narration and tool-calling failures.
- **Cognitive task planning & memory**: Dependency-aware DAG task decomposition (`core/cognition.py`), scaled dot-product retrieval attention (`core/attention.py`), local BM25 RAG (`core/rag.py`), and encrypted local memory (`core/crypto.py`).
- **Pluggable inference**: Runs on Ollama (`qwen2.5:7b` + `nomic-embed-text`), an optional Native AI Orchestrator (`core/native_ai/` using `llama-cpp-python` + `onnxruntime` + `lancedb`), or completely model-free deterministic mode (`engine.provider: none`).
- **Defense-in-depth safety**: Loopback-only server (`127.0.0.1`), `shell_commands: false` by default, interactive Allow/Deny confirmation gates (`core/confirm.py`), workspace path jail, and destructive-command blocklists.

## Quick Start

### Prerequisites

- Python 3.10+ (3.11 recommended)
- Optional for local LLM chat: [Ollama](https://ollama.com) (on macOS, `core/doctor.py` can install/start Ollama and pull default models if [Homebrew](https://brew.sh) is installed)

### Install and Run

```bash
git clone https://github.com/Hellopyru/Yasumi.git
cd Yasumi
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[symbolic]"
yasumi
```

You can also run directly without installing the console script:

```bash
python run.py
```

Environment overrides:

- `YASUMI_PORT=8842` — change the local server port (default `8842`).
- `YASUMI_BROWSER=1` — open Yasumi in your web browser instead of the `pywebview` desktop window.
- `YASUMI_NO_BROWSER=1` — run the FastAPI server headless (useful for testing/automation).
- `YASUMI_PREDICTION_MARKET_PATH=/path/to/repo` — optional external prediction-market integration path.
- `YASUMI_CRYPTO_SALT=<secret>` — optional custom KDF salt override for encrypted local storage.

### Optional: Native AI Orchestrator (Ollama Alternative)

Yasumi includes a native inference orchestrator in `core/native_ai/` supporting LRU VRAM management across SLM routing, MoE reasoning, ModernBERT embeddings, VLM vision, and MobileSAM segmentation:

```bash
pip install -e ".[native-ai]"
./download_models.sh
```

### Optional: macOS Native Helpers

Compiled binaries are intentionally excluded from version control. On macOS with Xcode Command Line Tools installed, build the optional native bridge or Cocoa WebKit shell from source:

```bash
./core/build_native.sh
./gui_cpp/build_gui.sh
```

## Five-View HUD

| Menu | Description |
|---|---|
| **HOME** | On-device assistant with deterministic media/math/search routing, streaming tool chips, and interactive Allow/Deny confirmation dialogs. |
| **TRADE** | Local market terminal (`yfinance`) with range charts, stats grid, watchlist movers, and technical + alternative-data indicators. *Not financial advice.* |
| **EVENTS** | Curated RSS headlines (Forbes, IGN, The Verge, Apple Newsroom, NYT) filterable by source. |
| **HISTORY** | Searchable SQLite session archive with optional Fernet encryption. |
| **CONFIG** | Live engine settings, power mode, capability toggles, dependency health (`/api/doctor`), and memory management. |

## Project Layout

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full technical design.

| Path | Responsibility |
|---|---|
| `run.py` | Desktop window & Uvicorn lifecycle entry point |
| `server/app.py` | FastAPI HTTP + WebSocket (`/ws/telemetry`) backend |
| `core/yasumi.py` | Core agent loop, `IDENTITY`, `THINKING_RULES`, confirmation & reflection orchestration |
| `core/tools.py` | Registered tools, Pydantic argument validation, workspace path jail |
| `core/dispatch.py`, `core/cognition.py` | Intent classification, tool scoping, and DAG task planning |
| `core/mathkit.py` | Safe AST arithmetic evaluator and symbolic solver |
| `core/reflection.py`, `core/memory.py`, `core/attention.py` | Self-correction, long-term memory, and attention-weighted recall |
| `core/native_ai/` | Optional local GGUF/ONNX orchestrator and VRAM manager |
| `ui/` | Zero-build HUD (`index.html`, `styles.css`, `app.js`, `boot.js`) |
| `tests/` | Offline unit test suite |

## Testing & Verification

Run the unit test suite offline (no Ollama server or GUI required):

```bash
python3 -m unittest discover -s tests -v
```

Or with `pytest`:

```bash
pip install -e ".[dev,symbolic]"
pytest -v
```

Check open-source readiness and Claude for Open Source criteria:

```bash
python3 scripts/check_oss_eligibility.py
```

## Security

See [SECURITY.md](SECURITY.md) for our vulnerability reporting process and security posture. Shell execution (`capabilities.shell_commands`) is disabled by default in `config.yaml`, and all destructive or outward-facing actions require explicit confirmation.

## Contributing

Contributions are welcome! Please read [CONTRIBUTING.md](CONTRIBUTING.md) and our [Code of Conduct](CODE_OF_CONDUCT.md) before opening a pull request.

## License

Yasumi is open-source software licensed under the [MIT License](LICENSE).
