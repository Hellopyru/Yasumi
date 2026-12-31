"""Human-in-the-loop gate for dangerous tool calls (zero-trust shell).

When the model wants to run a raw shell command, execution must PAUSE until
the user clicks Allow or Deny in the UI. The streaming turn (core/yasumi.py)
opens a pending confirmation, emits a `permission_request` NDJSON event, and
blocks on the returned Event; the `/api/permissions/confirm` endpoint
(server/app.py) resolves it from a separate request thread.

Everything is keyed by a short random token so multiple turns can't collide.
Public methods never raise.
"""

from __future__ import annotations

import threading
from typing import Dict, Optional


class PendingConfirmations:
    def __init__(self) -> None:
        self._d: Dict[str, Dict[str, object]] = {}
        self._lock = threading.Lock()

    def open(self, token: str) -> threading.Event:
        ev = threading.Event()
        with self._lock:
            self._d[token] = {"event": ev, "allowed": False}
        return ev

    def wait(self, token: str, timeout: float) -> Optional[bool]:
        """Block until resolved. True=allowed, False=denied, None=timed out."""
        with self._lock:
            entry = self._d.get(token)
        if not entry:
            return None
        signalled = entry["event"].wait(timeout)   # type: ignore[union-attr]
        with self._lock:
            entry = self._d.pop(token, None)
        if not signalled:
            return None
        return bool(entry and entry.get("allowed"))

    def resolve(self, token: str, allowed: bool) -> bool:
        """Called by the confirm endpoint. Returns False if token unknown."""
        with self._lock:
            entry = self._d.get(token)
            if not entry:
                return False
            entry["allowed"] = bool(allowed)
        entry["event"].set()   # type: ignore[union-attr]
        return True


# process-wide singleton shared by the core turn and the API endpoint
CONFIRMATIONS = PendingConfirmations()
