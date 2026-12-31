# Changelog

All notable changes to Yasumi will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- OSI-approved MIT `LICENSE`, PEP 621 `pyproject.toml`, and `yasumi` console entry point.
- Community health and governance documentation: `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `docs/ARCHITECTURE.md`, and GitHub issue/PR templates.
- GitHub Actions CI workflow (`.github/workflows/ci.yml`), OpenSSF Scorecard workflow (`.github/workflows/scorecard.yml`), and Dependabot configuration (`.github/dependabot.yml`).
- Offline unit test suite in `tests/` covering safe math evaluation, intent dispatch, cognition DAG planning, scaled dot-product attention, encryption, confirmation gates, safety blocklists, and repository hygiene.
- `gui_cpp/build_gui.sh` for building the optional native macOS WebKit shell from source.
- `scripts/check_oss_eligibility.py` for auditing repository OSS readiness and Claude for Open Source criteria.

### Changed
- Set `capabilities.shell_commands` to `false` by default in `config.yaml` to match documented safe-by-default posture.
- Upgraded `core/crypto.py` to generate and persist a per-installation random salt (`0600`) instead of a hardcoded static salt.
- Replaced machine-specific hardcoded paths in `core/financial_engine.py` and `core/yasumi.py` with environment configuration and repo-relative references.
- Removed decorative banner/labeled `#` comments across Python and shell sources for cleaner maintainability.
- Fixed `gui_cpp/main.mm` default server port (`8842` with `YASUMI_PORT` support) and `core/native_ai/sandbox.py` interpreter invocation (`sys.executable`).

### Removed
- Removed committed compiled binaries (`core/native_bridge.dylib`, `gui_cpp/YasumiGUI`, `Yasumi_Documentation.docx`) and obsolete one-off scratch/patch/dump scripts from repository root.

## [1.0.0] - 2026-08-17

### Added
- Initial release of Yasumi on-device AI assistant with FastAPI backend, vanilla-JS HUD, Ollama and Native AI Orchestrator backends, deterministic intent routers, cognitive task planning, reflection self-correction, knowledge recall, and trade/news terminals.
