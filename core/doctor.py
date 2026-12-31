"""Yasumi's doctor — keeps the model-runtime (Ollama) foundation healthy.

Runs at every startup (see run.py). For smooth operations it can:
  1. locate the OS package manager — Homebrew on macOS, Chocolatey/winget on
     Windows, apt/dnf/pacman/zypper on Linux — and explain how to get one,
  2. install Ollama through that package manager when it's missing,
  3. start the Ollama engine when it isn't running,
  4. pull the chat + embedding models named in config.yaml.

Each auto-action can be switched off under `dependencies:` in config.yaml.

Cross-platform note: macOS is the tested path. The Windows/Linux branches
(package-manager choice, ollama locations, engine start) are best-effort and
should be validated on the target OS. See core/platform_ops.py for the OS seam.
"""

from __future__ import annotations

import os
import subprocess
import time
from typing import Any, Dict, List, Optional

import requests

from core import platform_ops as pf

# Where the ollama binary tends to live, per OS (PATH is always tried first).
if pf.IS_WINDOWS:
    OLLAMA_CANDIDATES = [
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe"),
        r"C:\Program Files\Ollama\ollama.exe",
    ]
elif pf.IS_MAC:
    OLLAMA_CANDIDATES = [
        "/usr/local/bin/ollama",
        "/opt/homebrew/bin/ollama",
        "/Applications/Ollama.app/Contents/Resources/ollama",
    ]
else:
    OLLAMA_CANDIDATES = ["/usr/local/bin/ollama", "/usr/bin/ollama"]

# The ollama package id differs per manager (winget uses vendor.package ids).
OLLAMA_PKG_ID = {"brew": "ollama", "choco": "ollama", "winget": "Ollama.Ollama"}
# Manual install command shown when auto-install can't run.
OLLAMA_MANUAL = {"brew": "brew install ollama",
                 "choco": "choco install ollama -y",
                 "winget": "winget install Ollama.Ollama"}

GREEN, YELLOW, RED, DIM, RESET = "\033[32m", "\033[33m", "\033[31m", "\033[2m", "\033[0m"


def _say(mark: str, color: str, text: str) -> None:
    print("  %s%s%s %s" % (color, mark, RESET, text))


def find_ollama() -> Optional[str]:
    return pf.which("ollama", OLLAMA_CANDIDATES)


def find_brew() -> Optional[str]:
    """Back-compat shim: the brew path on macOS, else None."""
    mgr = pf.find_package_manager()
    return mgr[1] if mgr and mgr[0] == "brew" else None


def _version(cmd: List[str]) -> str:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        return (out.stdout or out.stderr).strip().splitlines()[0]
    except (OSError, subprocess.SubprocessError, IndexError):
        return "unknown version"


def server_running(base_url: str) -> bool:
    try:
        return requests.get(base_url.rstrip("/") + "/api/tags", timeout=2).ok
    except requests.RequestException:
        return False


def installed_models(base_url: str) -> List[str]:
    try:
        r = requests.get(base_url.rstrip("/") + "/api/tags", timeout=5)
        r.raise_for_status()
        return [m.get("name", "") for m in r.json().get("models", [])]
    except requests.RequestException:
        return []


def _model_present(name: str, models: List[str]) -> bool:
    # "qwen2.5:7b" matches exactly; "nomic-embed-text" matches "nomic-embed-text:latest"
    return any(m == name or m.split(":")[0] == name for m in models)


def _ollama_install_hint(mgr_name: Optional[str]) -> str:
    return OLLAMA_MANUAL.get(mgr_name or "",
                             "install Ollama from https://ollama.com/download")


def _stop_existing_ollama(mgr_path: Optional[str]) -> None:
    """Best-effort stop of any running ollama so we can restart it under our
    own high-performance environment. Never raises."""
    try:
        if pf.IS_MAC:
            if mgr_path:
                subprocess.run([mgr_path, "services", "stop", "ollama"],
                               capture_output=True, timeout=15)
            subprocess.run(["pkill", "-9", "ollama"], capture_output=True)
        elif pf.IS_WINDOWS:
            subprocess.run(["taskkill", "/F", "/IM", "ollama.exe"],
                           capture_output=True)
        else:
            subprocess.run(["pkill", "-9", "ollama"], capture_output=True)
    except (OSError, subprocess.SubprocessError):
        pass


def ensure_environment(config: Dict[str, Any]) -> Dict[str, Any]:
    """Check + repair the dependency chain. Returns a report dict; never raises."""
    deps = config.get("dependencies") or {}
    auto_install = bool(deps.get("auto_install", True))
    auto_start = bool(deps.get("auto_start_engine", True))
    auto_pull = bool(deps.get("auto_pull_models", True))
    base_url = config["engine"]["base_url"]
    wanted = [config["engine"]["model"], config["engine"]["embed_model"]]

    report: Dict[str, Any] = {"ok": True, "os": pf.OS_LABEL,
                              "package_manager": None, "ollama": None,
                              "engine": False, "models": {}, "notes": []}
    print("%s— dependency check (%s · package manager · Ollama) —%s"
          % (DIM, pf.OS_LABEL, RESET))

    mgr = pf.find_package_manager()          # (name, path) | None
    mgr_name = mgr[0] if mgr else None
    mgr_path = mgr[1] if mgr else None
    if mgr:
        report["package_manager"] = mgr_name
        _say("✓", GREEN, "%s — %s" % (mgr_name, _version([mgr_path, "--version"])))
    else:
        report["notes"].append("no package manager found")
        _say("✗", YELLOW, "No package manager — %s (needed so Yasumi can "
                          "install Ollama for you)" % pf.package_manager_hint())

    ollama = find_ollama()
    if not ollama and mgr and auto_install:
        _say("⟳", YELLOW, "Ollama missing — installing via %s "
                          "(this can take a few minutes)…" % mgr_name)
        pkg_id = OLLAMA_PKG_ID.get(mgr_name, "ollama")
        try:
            subprocess.run(pf.install_argv(mgr_name, mgr_path, pkg_id),
                           check=False)
        except OSError as exc:
            report["notes"].append("install ollama failed: %s" % exc)
        ollama = find_ollama()
    if ollama:
        report["ollama"] = ollama
        _say("✓", GREEN, "Ollama — %s" % _version([ollama, "--version"]))
    else:
        report["ok"] = False
        report["notes"].append("Ollama not installed")
        _say("✗", RED, "Ollama not installed — run: %s"
                       % _ollama_install_hint(mgr_name))
        return report  # nothing below can work

    # High-performance engine env — applies to Metal (macOS) and CUDA
    # (Windows/Linux NVIDIA) alike, and is harmless where unsupported.
    custom_env = os.environ.copy()
    custom_env["OLLAMA_FLASH_ATTENTION"] = "1"
    custom_env["OLLAMA_KV_CACHE_TYPE"] = "q8_0"
    # Multiple KV-cache slots. Yasumi hits the SAME model with several
    # different prompt prefixes — the tool-bearing turn (~4.5k-token
    # identity+rules+tools head), the tool-free small-talk turn, and the
    # background fact-extraction / titling calls each have their own prefix.
    # With a single slot they evict each other's cached prefix, so the next
    # turn keeps paying a ~20s cold re-prefill of that big head. Separate
    # slots let each prefix stay resident (and run concurrently).
    custom_env.setdefault("OLLAMA_NUM_PARALLEL", "3")
    custom_env.setdefault("OLLAMA_MAX_LOADED_MODELS", "2")

    if auto_start:
        # On Windows, Ollama normally runs as a background service / tray app
        # that already owns the port — don't fight it, adopt it. (Our perf env
        # only takes effect when Yasumi starts the server itself.)
        if pf.IS_WINDOWS and server_running(base_url):
            report["engine"] = True
            _say("✓", GREEN, "Ollama engine already running")
        else:
            _say("⟳", YELLOW, "Enabling GPU acceleration "
                              "(Flash Attention + q8_0 KV cache)…")
            _stop_existing_ollama(mgr_path)
            try:
                pf.popen_detached([ollama, "serve"], env=custom_env)
            except OSError as exc:
                report["notes"].append("could not start ollama serve: %s" % exc)
            for _ in range(25):
                if server_running(base_url):
                    report["engine"] = True
                    break
                time.sleep(1)
            if report["engine"]:
                _say("✓", GREEN, "Ollama engine is up")
        if not report["engine"]:
            report["ok"] = False
            report["notes"].append("engine did not come up")
            _say("✗", RED, "Engine did not come up — try `ollama serve` manually")
            return report
    else:
        report["ok"] = False
        report["notes"].append("engine not running (auto_start_engine off)")
        _say("✗", RED, "Ollama engine not running — start it with `ollama serve`")
        return report

    have = installed_models(base_url)
    for model in wanted:
        if _model_present(model, have):
            report["models"][model] = True
            _say("✓", GREEN, "model %s" % model)
        elif auto_pull:
            _say("⟳", YELLOW, "pulling model %s (one-time download)…" % model)
            try:
                subprocess.run([ollama, "pull", model], check=False)
            except OSError as exc:
                report["notes"].append("pull %s failed: %s" % (model, exc))
            ok = _model_present(model, installed_models(base_url))
            report["models"][model] = ok
            _say("✓" if ok else "✗", GREEN if ok else RED,
                 "model %s%s" % (model, "" if ok else " — pull failed"))
            if not ok:
                report["ok"] = False
        else:
            report["models"][model] = False
            report["ok"] = False
            _say("✗", RED, "model %s missing — run: ollama pull %s" % (model, model))

    return report


def quick_report(config: Dict[str, Any]) -> Dict[str, Any]:
    """Non-mutating health snapshot (for the /api/doctor endpoint)."""
    base_url = config["engine"]["base_url"]
    have = installed_models(base_url)
    mgr = pf.find_package_manager()
    return {
        "os": pf.OS_LABEL,
        "package_manager": mgr[0] if mgr else None,
        "package_manager_path": mgr[1] if mgr else None,
        "brew": (mgr[1] if mgr and mgr[0] == "brew" else None),
        "ollama": find_ollama(),
        "engine_running": server_running(base_url),
        "models": {m: _model_present(m, have)
                   for m in [config["engine"]["model"],
                             config["engine"]["embed_model"]]},
    }
