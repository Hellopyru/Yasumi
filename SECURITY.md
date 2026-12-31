# Security Policy

## Supported Versions

Security fixes are applied to the latest release on the `main` branch.

| Version | Supported |
| ------- | --------- |
| 1.x     | Yes       |

## Reporting a Vulnerability

If you discover a security vulnerability in Yasumi, please **do not** open a public GitHub issue with exploit details.

Instead, report it privately via **GitHub Security Advisories** (`Security` -> `Advisories` -> `Report a vulnerability` on this repository). Please include:

- A clear description of the issue and affected files/endpoints.
- Reproduction steps or a minimal proof of concept.
- Potential impact and any suggested remediation.

You can expect an acknowledgment within 72 hours and coordinated disclosure once a fix is ready.

## Security Design Principles

Yasumi executes local assistant actions and is designed around defense-in-depth defaults:

- **Loopback-only server**: The FastAPI server binds to `127.0.0.1` by default and is not exposed to LAN/WAN interfaces.
- **Safe defaults**: `capabilities.shell_commands` is `false` by default in `config.yaml`.
- **Explicit confirmation gates**: High-impact tools (`run_shell`, `run_powershell`, `write_file`, `run_python`, `run_cpp`, `autonomous_agent`, and unattended send modes) pause for explicit user Allow/Deny approval via `core/confirm.py`.
- **Workspace path jail**: File writes are constrained to the dedicated `workspace/` directory, and path traversal outside permitted roots is blocked.
- **Destructive command screening**: `core/autonomous_agent.py` and shell safeguards screen proposed commands against destructive Unix and PowerShell patterns.
- **Safe math evaluation**: `core/mathkit.py` parses arithmetic via a strict AST whitelist (no `eval()`) with result size and exponent caps to prevent CPU/memory DoS.
- **Encrypted local storage**: `core/crypto.py` uses PBKDF2-HMAC-SHA256 (480,000 iterations) with a per-installation random salt (`0600`) and Fernet authenticated encryption when a master password is enabled.
