# Contributing to Yasumi

Contributions of all kinds are welcome — bug fixes, cross-platform support (Linux/Windows parity), new tools, media providers, tests, and documentation improvements.

## Getting Started

1. Fork the repository and clone your fork:
   ```bash
   git clone https://github.com/Hellopyru/Yasumi.git
   cd Yasumi
   ```
2. Create a Python 3.10+ virtual environment and install dependencies:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e ".[dev,symbolic]"
   ```
3. Run the offline test suite (no Ollama server or macOS GUI required):
   ```bash
   python -m unittest discover -s tests -v
   ```
   Or with pytest:
   ```bash
   pytest -v
   ```

## Coding Standards

- Keep modules plain, readable, and well-tested.
- Avoid decorative `# ===` / `# ---` comment banners or obvious line-by-line narration comments; use docstrings and concise comments only to explain non-obvious invariants or trade-offs.
- Never hardcode user-specific machine paths (e.g., `/Users/<name>/...`) or commit compiled binaries (`.dylib`, `.so`, Mach-O executables), runtime `data/`, or secrets.
- Any new tool with side effects must respect capability flags in `config.yaml` and, if destructive or outward-facing, be registered in `_CONFIRM_TOOLS` (`core/yasumi.py`) and `_PROTECTED_TOOLS` (`core/toolfix.py`).

## Pull Request Process

1. Create a feature branch from `main`.
2. Add or update unit tests in `tests/` covering your changes.
3. Verify syntax and tests pass locally before opening your pull request.
4. Keep pull requests focused and describe what changed and how you tested it.

## Good First Areas to Contribute

- **Cross-platform drivers**: Windows/Linux implementations in `core/platform_ops.py`, `core/device.py`, and `core/player.py`.
- **New media or tool providers**: Add a `Provider` in `core/player.py` or a read-only tool in `core/tools.py`.
- **Test coverage**: Expand unit tests for routing, RAG retrieval, reflection rules, and tool argument repair.
- **Native AI backends**: Improve GGUF/ONNX loaders and model configuration in `core/native_ai/`.
