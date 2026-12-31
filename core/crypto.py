import base64
import os
import sys
from pathlib import Path
from typing import Any, Optional

try:
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    HAS_CRYPTOGRAPHY = True
except ImportError:
    Fernet = None  # type: ignore[assignment]
    hashes = None  # type: ignore[assignment]
    PBKDF2HMAC = None  # type: ignore[assignment]
    HAS_CRYPTOGRAPHY = False

_MASTER_FERNET: Optional[Any] = None


def _default_salt_path() -> Path:
    if getattr(sys, "frozen", False):
        return Path.home() / "Library" / "Application Support" / "Yasumi" / "data" / "crypto.salt"
    root = Path(__file__).resolve().parent.parent
    return root / "data" / "crypto.salt"


def _load_or_create_salt(salt_path: Optional[Path] = None) -> bytes:
    env_salt = os.environ.get("YASUMI_CRYPTO_SALT", "").strip()
    if env_salt:
        return env_salt.encode("utf-8")

    path = salt_path or _default_salt_path()
    if path.exists():
        raw = path.read_bytes()
        if len(raw) >= 16:
            return raw

    path.parent.mkdir(parents=True, exist_ok=True)
    salt = os.urandom(16)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(salt)
    return salt


def set_master_password(password: str, salt_path: Optional[Path] = None) -> None:
    """Derive a Fernet key from the master password using a per-install salt."""
    if not HAS_CRYPTOGRAPHY:
        raise ImportError("cryptography is required for master-password encryption")
    global _MASTER_FERNET
    salt = _load_or_create_salt(salt_path)
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=480000,
    )
    key = base64.urlsafe_b64encode(kdf.derive(password.encode("utf-8")))
    _MASTER_FERNET = Fernet(key)


def reset() -> None:
    """Clear the active encryption key from memory."""
    global _MASTER_FERNET
    _MASTER_FERNET = None


def encrypt(data: str) -> str:
    """Encrypt a string when a master password is active; otherwise return it unchanged."""
    if not _MASTER_FERNET:
        return data
    return _MASTER_FERNET.encrypt(data.encode("utf-8")).decode("utf-8")


def decrypt(data: str) -> str:
    """Decrypt a string when a master password is active; fall back to input on plaintext/mismatch."""
    if not _MASTER_FERNET:
        return data
    try:
        return _MASTER_FERNET.decrypt(data.encode("utf-8")).decode("utf-8")
    except Exception:
        return data


def is_ready() -> bool:
    return _MASTER_FERNET is not None
