"""Launch Yasumi.

    .venv/bin/python run.py

By default Yasumi opens as its own on-device app window (pywebview).

Env overrides:
    YASUMI_PORT=8842        pick another port
    YASUMI_BROWSER=1        open in the web browser instead of the app window
    YASUMI_NO_BROWSER=1     server only, no window/browser (headless/testing)
"""

import os
import shutil
import socket
import sys
import threading
import time
import webbrowser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import uvicorn
import yaml

if getattr(sys, "frozen", False):
    ROOT = sys._MEIPASS  # type: ignore[attr-defined]
    USER_DIR = os.path.expanduser("~/Library/Application Support/Yasumi")
    os.makedirs(USER_DIR, exist_ok=True)
    CONFIG_PATH = os.path.join(USER_DIR, "config.yaml")
    if not os.path.exists(CONFIG_PATH):
        shutil.copy2(os.path.join(ROOT, "config.yaml"), CONFIG_PATH)
else:
    ROOT = os.path.dirname(os.path.abspath(__file__))
    CONFIG_PATH = os.path.join(ROOT, "config.yaml")

with open(CONFIG_PATH, "r", encoding="utf-8") as f:
    cfg = yaml.safe_load(f)

host = cfg["server"]["host"]
port = int(os.environ.get("YASUMI_PORT", cfg["server"]["port"]))
url = "http://%s:%d" % (host, port)

_server = None  # type: ignore[assignment]


def _port_in_use() -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def _start_server_thread() -> None:
    """Run uvicorn in the background so macOS GUI stays on the main thread."""
    global _server
    config = uvicorn.Config("server.app:app", host=host, port=port, log_level="warning")
    _server = uvicorn.Server(config)

    def serve() -> None:
        _server.run()

    threading.Thread(target=serve, daemon=True).start()


def _stop_server() -> None:
    """Signal uvicorn to shut down cleanly so shutdown hooks flush DBs."""
    if _server is not None:
        _server.should_exit = True
        deadline = time.time() + 5.0
        while getattr(_server, "started", False) and time.time() < deadline:
            if not _port_in_use():
                break
            time.sleep(0.1)


def _wait_until_ready(timeout: float = 20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _port_in_use():
            return True
        time.sleep(0.2)
    return False


def _open_app_window() -> None:
    """Open Yasumi in a native app window and block until it closes."""
    import webview

    webview.create_window(
        cfg["assistant"]["name"],
        url,
        width=1280,
        height=840,
        min_size=(980, 640),
        background_color="#0a0c10",
    )
    webview.start()


def main() -> None:
    banner = r"""
    ▌ ▌ ▞▀▖ ▞▀▖ ▌ ▌ ▙▗▌ ▜▘
    ▝▞  ▙▄▖ ▚▄  ▌ ▌ ▌▘▌ ▐
     ▌  ▖ ▌ ▖ ▌ ▌ ▌ ▌ ▌ ▐
     ▘  ▝▀  ▝▀  ▝▀▘ ▘ ▘ ▀▘   on-device intelligence
    """
    print(banner)

    from core.doctor import ensure_environment

    report = ensure_environment(cfg)
    if not report["ok"]:
        print("\n  Yasumi will still start, but the engine is unavailable —")
        print("  fix the items above, then restart.\n")

    headless = bool(os.environ.get("YASUMI_NO_BROWSER"))
    force_browser = bool(os.environ.get("YASUMI_BROWSER"))
    reattach = _port_in_use()

    print("\n  → %s\n" % url)

    if headless:
        if reattach:
            sys.exit(
                "  Port %d is already in use — quit the other Yasumi "
                "or set YASUMI_PORT." % port
            )
        uvicorn.run("server.app:app", host=host, port=port, log_level="warning")
        sys.exit(0)

    if reattach:
        print(
            "  Port %d is already serving — opening a window onto the "
            "running Yasumi.\n" % port
        )
    else:
        _start_server_thread()
        if not _wait_until_ready():
            sys.exit(
                "  The server didn't come up — check the messages "
                "above (is the port free?)."
            )

    if not force_browser:
        try:
            _open_app_window()
            if not reattach:
                _stop_server()
            sys.exit(0)
        except ImportError:
            print(
                "  pywebview isn't installed — falling back to the "
                "browser. For the app window:"
            )
            print("      .venv/bin/pip install pywebview\n")
        except Exception as exc:
            print(
                "  Couldn't open the app window (%s) — using the "
                "browser instead." % exc
            )

    webbrowser.open(url)
    print("  Yasumi is running in your browser. Press Ctrl-C to stop.")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
