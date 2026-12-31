"""Cross-platform OS operations — the seam that lets Yasumi run beyond macOS.

Yasumi was built on macOS; almost every "do something to the machine" tool
reaches for an Apple primitive (osascript, open -a, networksetup, brew,
system_profiler). This module centralises the OS-specific pieces so the rest
of the code can ask for an *intent* — "open this app", "which package manager
do we have", "start a detached server" — and get the right implementation for
the host OS.

Supported: macOS (Darwin), Windows (nt), Linux (best-effort).

Nothing here raises — every helper returns a value/flag or an (ok, detail)
tuple and degrades gracefully, because it runs on the hot path of a chat turn.

WARNING: the Windows and Linux branches were authored on macOS and could not
be exercised there. They are best-effort and must be validated on the target
OS before being trusted.
"""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import webbrowser
from typing import List, Optional, Tuple

_SYSTEM = platform.system()            # 'Darwin' | 'Windows' | 'Linux' | ...
IS_MAC = _SYSTEM == "Darwin"
IS_WINDOWS = _SYSTEM == "Windows"
IS_LINUX = _SYSTEM == "Linux"

# Human-friendly OS label for prompts / logs / UI.
OS_LABEL = {"Darwin": "macOS", "Windows": "Windows", "Linux": "Linux"}.get(
    _SYSTEM, _SYSTEM or "unknown OS")


def which(binary: str, candidates: Optional[List[str]] = None) -> Optional[str]:
    """PATH lookup first, then a list of well-known absolute locations."""
    found = shutil.which(binary)
    if found:
        return found
    for c in candidates or []:
        try:
            if c and os.path.exists(c):
                return c
        except OSError:
            continue
    return None


def find_package_manager() -> Optional[Tuple[str, str]]:
    """(name, path) of the host's package manager, or None if none is found.

    Windows prefers Chocolatey (brew's closest analogue) and falls back to
    winget, which ships with modern Windows via the App Installer.
    """
    if IS_MAC:
        p = which("brew", ["/opt/homebrew/bin/brew", "/usr/local/bin/brew"])
        return ("brew", p) if p else None
    if IS_WINDOWS:
        p = which("choco", [r"C:\ProgramData\chocolatey\bin\choco.exe"])
        if p:
            return ("choco", p)
        p = which("winget")
        if p:
            return ("winget", p)
        return None
    if IS_LINUX:
        for name in ("apt-get", "dnf", "pacman", "zypper"):
            p = which(name)
            if p:
                return (name, p)
        return None
    return None


def install_argv(mgr_name: str, mgr_path: str, package_id: str) -> List[str]:
    """Non-interactive install command for a manager + already-mapped id.

    `package_id` must already be the id that *this* manager expects (e.g.
    "ollama" for brew/choco but "Ollama.Ollama" for winget) — callers own the
    per-manager id mapping since only they know the package.
    """
    if mgr_name == "brew":
        return [mgr_path, "install", package_id]
    if mgr_name == "choco":
        return [mgr_path, "install", package_id, "-y"]
    if mgr_name == "winget":
        return [mgr_path, "install", "--id", package_id, "-e",
                "--accept-source-agreements", "--accept-package-agreements"]
    if mgr_name == "pacman":
        return ["sudo", mgr_path, "-S", "--noconfirm", package_id]
    if mgr_name in ("apt-get", "dnf", "zypper"):
        return ["sudo", mgr_path, "install", "-y", package_id]
    return [mgr_path, "install", package_id]


def package_manager_hint() -> str:
    """How to obtain a package manager, shown when none is found."""
    if IS_MAC:
        return "install Homebrew from https://brew.sh"
    if IS_WINDOWS:
        return ("install Chocolatey from https://chocolatey.org/install "
                "or enable winget (App Installer, from the Microsoft Store)")
    if IS_LINUX:
        return "use your distro's package manager (apt, dnf, pacman, …)"
    return "install a package manager for your OS"


def open_url(url: str) -> bool:
    """Open a URL in the default browser. `webbrowser` is already portable."""
    try:
        return bool(webbrowser.open(url))
    except Exception:
        return False


def open_path(path: str) -> bool:
    """Reveal a file or folder with the OS default handler."""
    try:
        if IS_MAC:
            subprocess.Popen(["open", path])
        elif IS_WINDOWS:
            os.startfile(path)  # type: ignore[attr-defined]  # Windows-only
        else:
            subprocess.Popen(["xdg-open", path])
        return True
    except Exception:
        return False


def open_app(name: str) -> Tuple[bool, str]:
    """Launch an application by display name / executable. Best-effort per OS.

    Returns (ok, detail) — detail carries the error text on failure.
    """
    try:
        if IS_MAC:
            r = subprocess.run(["open", "-a", name], capture_output=True,
                               text=True, timeout=15)
            return (r.returncode == 0, (r.stderr or "").strip())
        if IS_WINDOWS:
            # `start` resolves Start-menu app names and PATH executables; the
            # empty "" is start's (required) window-title argument.
            r = subprocess.run(["cmd", "/c", "start", "", name],
                               capture_output=True, text=True, timeout=15)
            return (r.returncode == 0, (r.stderr or "").strip())
        exe = which(name)
        if exe:
            subprocess.Popen([exe])
            return (True, "")
        subprocess.Popen(["xdg-open", name])
        return (True, "")
    except Exception as exc:
        return (False, str(exc))


def popen_detached(argv: List[str], env: Optional[dict] = None) -> subprocess.Popen:
    """Start a long-lived background process (e.g. `ollama serve`) detached
    from Yasumi so it survives independently and doesn't hold our stdio.

    Windows uses DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP (guarded via
    getattr so the reference is valid when imported on other platforms);
    POSIX uses start_new_session.
    """
    kwargs: dict = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        env=env)
    if IS_WINDOWS:
        flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
                 | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(argv, **kwargs)
