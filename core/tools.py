"""Yasumi's hands — the tool registry.

Every ability the LLM has to operate this Mac or reach the web lives here.
(One exception: media playback — the play_* tools — lives in
``core/player.py`` and is registered here from its provider registry.)
Design rules:
  * ``Registry.execute`` NEVER raises — every failure comes back as a short
    human-readable string the model can relay.
  * Tools are gated by ``config["capabilities"]``; disabled gates are both
    hidden from ``schemas()`` and refused at execution time.
  * Every subprocess and network call has a timeout; the machine may be
    offline and the tools must degrade gracefully.
"""

from __future__ import annotations

import html
import json
import os
import re
import subprocess
import tempfile
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

import requests
from bs4 import BeautifulSoup
from pydantic import ConfigDict, ValidationError, create_model

from core import device, jokes, mathkit, native, player, toolfix

# JSON-schema type → Python type for the Pydantic tool-argument models
_JSON_PYTYPE = {
    "string": str, "integer": int, "number": float,
    "boolean": bool, "array": list, "object": dict,
}


def _build_arg_model(name: str, properties: Dict[str, Any],
                     required: List[str]):
    """Build a Pydantic model that validates one tool's argument payload.

    coerce_numbers_to_str keeps it lenient (a model that emits 5 for a
    string field still validates); extra='ignore' drops any hallucinated
    keys. Field names that aren't valid identifiers are skipped (left
    unvalidated) rather than crashing model creation.
    """
    fields: Dict[str, Any] = {}
    req = set(required or [])
    for field, spec in (properties or {}).items():
        if not (isinstance(field, str) and field.isidentifier()):
            continue
        pytype = _JSON_PYTYPE.get((spec or {}).get("type"), Any)
        if field in req:
            fields[field] = (pytype, ...)
        else:
            fields[field] = (Optional[pytype], None)
    try:
        return create_model(
            "Args_" + re.sub(r"\W", "_", name),
            __config__=ConfigDict(extra="ignore", coerce_numbers_to_str=True),
            **fields)
    except Exception:
        return None

USER_AGENT = "Mozilla/5.0 (Macintosh) Yasumi/1.0"
# Google serves the classic parseable HTML to a real browser UA
BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
              "AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/124.0.0.0 Safari/537.36")
SUBPROCESS_TIMEOUT = 5  # default seconds for any subprocess


def _as_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _as_int(value: Any, default: int = 0) -> int:
    try:
        if isinstance(value, bool):
            return int(value)
        return int(float(str(value).strip().rstrip("%")))
    except (TypeError, ValueError):
        return default


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("true", "1", "yes", "on")


def _num(value: Any) -> Optional[float]:
    """float() with NaN/None safety — returns None when unusable."""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if f != f:
        return None
    return f


def _run(cmd: List[str], timeout: int = SUBPROCESS_TIMEOUT
         ) -> subprocess.CompletedProcess:
    """Run a command list, always with a timeout. May raise; callers catch."""
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _esc(text: str) -> str:
    """Escape a string for embedding inside an AppleScript double-quoted literal."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _osascript(script: str, timeout: int = 8) -> subprocess.CompletedProcess:
    return subprocess.run(["osascript", "-e", script],
                          capture_output=True, text=True, timeout=timeout)


def _app_is_running(app: str) -> bool:
    try:
        if native.is_app_running(app):
            return True
        proc = _osascript('application "%s" is running' % _esc(app))
        return proc.returncode == 0 and proc.stdout.strip().lower() == "true"
    except Exception:
        return False


def _dry_run() -> bool:
    """Rehearsal mode: outward-facing/state-changing tools report what they
    WOULD do (with the fully-resolved recipient/target) instead of doing it.
    Set YASUMI_DRY_RUN=1 to enable — used for safe verification and for the
    user to preview an automation before letting it fire for real."""
    return os.environ.get("YASUMI_DRY_RUN", "").strip() not in ("", "0",
                                                                "false")


_APP_ALIASES = {
    "chrome": "Google Chrome",
    "google chrome": "Google Chrome",
    "vscode": "Visual Studio Code",
    "vs code": "Visual Studio Code",
    "code": "Visual Studio Code",
    "settings": "System Settings",
    "system settings": "System Settings",
    "system preferences": "System Settings",
    "word": "Microsoft Word",
    "excel": "Microsoft Excel",
    "powerpoint": "Microsoft PowerPoint",
    "itunes": "Music",
    "text edit": "TextEdit",
    "activity monitor": "Activity Monitor",
}


def _resolve_app_name(name: str) -> str:
    return _APP_ALIASES.get(name.strip().lower(), name.strip())


def _tool_open_app(args: Dict[str, Any]) -> str:
    name = _as_str(args.get("name"))
    if not name:
        return "Tell me which app to open."
    candidates: List[str] = []
    for cand in (name, _resolve_app_name(name), name.title(),
                 _resolve_app_name(name).title()):
        if cand and cand not in candidates:
            candidates.append(cand)
    last_err = ""
    for cand in candidates:
        try:
            if native.open_app(cand):
                return "Opened %s natively." % cand
                
            proc = _run(["open", "-a", cand], timeout=SUBPROCESS_TIMEOUT)
            if proc.returncode == 0:
                return "Opened %s." % cand
            last_err = (proc.stderr or "").strip()
        except Exception as exc:
            last_err = str(exc)
    return "Couldn't open '%s'. %s" % (name, last_err or "App not found.")


def _tool_quit_app(args: Dict[str, Any]) -> str:
    name = _as_str(args.get("name"))
    if not name:
        return "Tell me which app to quit."
    app = _resolve_app_name(name)
    try:
        proc = _osascript('tell application "%s" to quit' % _esc(app))
        if proc.returncode == 0:
            return "Quit %s." % app
        return "Couldn't quit %s: %s" % (app, (proc.stderr or "").strip()
                                         or "no response")
    except Exception as exc:
        return "Couldn't quit %s: %s" % (app, exc)


def _tool_set_volume(args: Dict[str, Any]) -> str:
    try:
        if "mute" in args and args.get("mute") is not None:
            muted = _as_bool(args.get("mute"))
            proc = _osascript("set volume output muted %s"
                              % ("true" if muted else "false"))
            if proc.returncode == 0:
                return "Muted." if muted else "Unmuted."
            return "Couldn't change mute: %s" % (proc.stderr or "").strip()
        if args.get("level") is None:
            return "Give a volume level 0-100, or mute=true."
        level = max(0, min(100, _as_int(args.get("level"))))
        proc = _osascript("set volume output volume %d" % level)
        if proc.returncode == 0:
            return "Volume set to %d%%." % level
        return "Couldn't set volume: %s" % (proc.stderr or "").strip()
    except Exception as exc:
        return "Couldn't set volume: %s" % exc


def _tool_media_control(args: Dict[str, Any]) -> str:
    action = _as_str(args.get("action")).lower()
    commands = {"play": "play", "pause": "pause",
                "next": "next track", "previous": "previous track"}
    if action not in commands:
        return "Unknown media action '%s'. Use play, pause, next or previous." % action
    for app in ("Spotify", "Music"):
        if not _app_is_running(app):
            continue
        try:
            proc = _osascript('tell application "%s" to %s'
                              % (app, commands[action]))
            if proc.returncode == 0:
                return "%s: %s." % (app, action)
        except Exception:
            continue
    return "No music player is running (tried Spotify and Music)."


def _tool_apple_music_control(args: Dict[str, Any]) -> str:
    action = _as_str(args.get("action", "play"))
    value = _as_str(args.get("value", ""))
    query = _as_str(args.get("query", ""))
    return player.apple_music_action(action=action, value=value, query=query)


def _tool_take_screenshot(args: Dict[str, Any]) -> str:
    path = os.path.expanduser(
        time.strftime("~/Desktop/yasumi_screenshot_%H%M%S.png"))
    try:
        proc = _run(["screencapture", "-x", path], timeout=10)
        if proc.returncode == 0 and os.path.exists(path):
            return "Screenshot saved to %s" % path
        return "Screenshot failed: %s" % ((proc.stderr or "").strip()
                                          or "screencapture returned an error "
                                          "(check Screen Recording permission)")
    except Exception as exc:
        return "Screenshot failed: %s" % exc


def _tool_open_path(args: Dict[str, Any]) -> str:
    raw = _as_str(args.get("path"))
    if not raw:
        return "Give me a file or folder path to open."
    path = os.path.expanduser(raw)
    if not os.path.exists(path):
        return "Path not found: %s" % path
    try:
        proc = _run(["open", path], timeout=SUBPROCESS_TIMEOUT)
        if proc.returncode == 0:
            return "Opened %s." % path
        return "Couldn't open %s: %s" % (path, (proc.stderr or "").strip())
    except Exception as exc:
        return "Couldn't open %s: %s" % (path, exc)


# write_file / open_in_chrome — the "make me a runnable file" pipeline.
# This is the pair that was missing when Yasumi narrated "Creating
# FPS Game.html…" but produced nothing: no tool could actually put bytes
# on disk or open them. Files land in a dedicated, writable workspace so
# the model can never scribble over arbitrary paths.
_WORKSPACE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "workspace")
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._ ()\-]+")
_MAX_WRITE_BYTES = 5 * 1024 * 1024   # 5 MB — plenty for code/docs, not a bomb


def _workspace_path(filename: str) -> Optional[str]:
    """Resolve a user filename to a path strictly inside the workspace.

    Strips any directory components and unsafe characters, then verifies the
    result stays within _WORKSPACE (defence against '../' traversal). Returns
    None if the name can't be made safe.
    """
    name = os.path.basename(_as_str(filename).replace("\\", "/"))
    name = _SAFE_NAME.sub("_", name).strip(" .") or ""
    if not name:
        return None
    if "." not in name:
        name += ".txt"
    os.makedirs(_WORKSPACE, exist_ok=True)
    full = os.path.realpath(os.path.join(_WORKSPACE, name))
    root = os.path.realpath(_WORKSPACE)
    if full != root and not full.startswith(root + os.sep):
        return None
    return full


def _tool_write_file(args: Dict[str, Any]) -> str:
    filename = _as_str(args.get("filename"))
    content = args.get("content")
    if content is None:
        content = ""
    if not isinstance(content, str):
        content = str(content)
    if not filename:
        return "Give me a filename, e.g. 'game.html'."
    if len(content.encode("utf-8", "ignore")) > _MAX_WRITE_BYTES:
        return "That content is too large to write (limit 5 MB)."
    path = _workspace_path(filename)
    if not path:
        return "That filename isn't valid. Use something like 'game.html'."
    try:
        from pathlib import Path
        Path(path).write_text(content, encoding="utf-8")
    except Exception as exc:
        return "Couldn't write the file: %s" % exc
    return ("Wrote %s (%d chars) to %s. Use open_in_chrome to run it."
            % (os.path.basename(path), len(content), path))


def _tool_open_in_chrome(args: Dict[str, Any]) -> str:
    raw = _as_str(args.get("filepath") or args.get("path") or args.get("filename"))
    if not raw:
        return "Give me the file to open."
    # a bare name is resolved inside the workspace; an explicit path is used
    # as-is (after ~ expansion) so previously-created files still open
    if os.path.sep not in raw and not raw.startswith("~"):
        path = _workspace_path(raw) or os.path.expanduser(raw)
    else:
        path = os.path.expanduser(raw)
    if not path or not os.path.exists(path):
        return "File not found: %s" % raw
    url = "file://" + path if os.path.isabs(path) else path
    # prefer Chrome; fall back to the default browser if Chrome isn't installed
    try:
        proc = _run(["open", "-a", "Google Chrome", path], timeout=SUBPROCESS_TIMEOUT)
        if proc.returncode == 0:
            return "Opened %s in Chrome." % os.path.basename(path)
    except Exception:
        pass
    try:
        import webbrowser
        if webbrowser.open(url):
            return "Opened %s in your browser." % os.path.basename(path)
        proc = _run(["open", path], timeout=SUBPROCESS_TIMEOUT)
        if proc.returncode == 0:
            return "Opened %s." % os.path.basename(path)
        return "Couldn't open %s: %s" % (path, (proc.stderr or "").strip())
    except Exception as exc:
        return "Couldn't open %s: %s" % (path, exc)


def _tool_list_folder(args: Dict[str, Any]) -> str:
    raw = _as_str(args.get("path")) or "~"
    path = os.path.expanduser(raw)
    if not os.path.exists(path):
        return "Path not found: %s" % path
    if not os.path.isdir(path):
        return "%s is a file, not a folder." % path
    try:
        entries = sorted(os.listdir(path), key=str.lower)
    except OSError as exc:
        return "Couldn't read %s: %s" % (path, exc)
    if not entries:
        return "%s is empty." % path
    lines = []
    for name in entries[:30]:
        marker = "/" if os.path.isdir(os.path.join(path, name)) else ""
        lines.append(name + marker)
    extra = len(entries) - 30
    body = "\n".join(lines)
    if extra > 0:
        body += "\n… and %d more" % extra
    return "%s:\n%s" % (path, body)


_TEXTUTIL_EXTS = (".docx", ".doc", ".rtf", ".rtfd", ".odt", ".html",
                  ".htm", ".webarchive")
_MAX_FILE_MB = 20
_MAX_FILE_TEXT = 4000


def _read_pdf_text(path: str) -> Optional[str]:
    """Extract PDF text via macOS PDFKit (pyobjc ships with pywebview)."""
    try:
        from Foundation import NSURL
        from Quartz import PDFDocument
        doc = PDFDocument.alloc().initWithURL_(NSURL.fileURLWithPath_(path))
        if doc is None:
            return None
        return str(doc.string() or "")
    except Exception:
        return None


def _tool_read_file(args: Dict[str, Any]) -> str:
    raw = _as_str(args.get("path"))
    if not raw:
        return "Give me the path of the file to read."
    
    if os.path.sep not in raw and not raw.startswith("~"):
        path = _workspace_path(raw) or os.path.expanduser(raw)
    else:
        path = os.path.expanduser(raw)
        
    full = os.path.realpath(path)
    root = os.path.realpath(_WORKSPACE)
    if full != root and not full.startswith(root + os.sep):
        return "Access denied: Cannot read outside of the workspace directory."

    if not os.path.exists(path):
        return "File not found: %s" % path
    if os.path.isdir(path):
        return "%s is a folder — use list_folder for folders." % path
    try:
        if os.path.getsize(path) > _MAX_FILE_MB * 1024 * 1024:
            return "%s is larger than %d MB — too big to read." \
                % (path, _MAX_FILE_MB)
    except OSError as exc:
        return "Couldn't check %s: %s" % (path, exc)

    ext = os.path.splitext(path)[1].lower()
    text: Optional[str] = None
    try:
        if ext == ".pdf":
            text = _read_pdf_text(path)
            if text is None:
                return "Couldn't extract text from %s (unreadable PDF)." % path
        elif ext in _TEXTUTIL_EXTS:
            proc = _run(["textutil", "-convert", "txt", path, "-stdout"],
                        timeout=15)
            if proc.returncode != 0:
                return "Couldn't convert %s: %s" \
                    % (path, (proc.stderr or "").strip() or "textutil error")
            text = proc.stdout
        else:  # treat everything else as plain text
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read(_MAX_FILE_TEXT * 4)
            if "\x00" in text[:1000]:
                return ("%s looks like a binary file, not readable text."
                        % path)
    except Exception as exc:
        return "Couldn't read %s: %s" % (path, exc)

    text = " ".join((text or "").split())
    if not text:
        return "%s contains no readable text." % path
    clipped = text[:_MAX_FILE_TEXT]
    note = "" if len(text) <= _MAX_FILE_TEXT else \
        "\n[…truncated — %d characters total]" % len(text)
    return "%s\n\n%s%s" % (path, clipped, note)


def _tool_speak(args: Dict[str, Any]) -> str:
    text = _as_str(args.get("text"))
    if not text:
        return "Give me something to say."
    try:
        subprocess.Popen(["say", text[:400]],
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        return "Speaking."
    except Exception as exc:
        return "Couldn't speak: %s" % exc


def _tool_sleep_display(args: Dict[str, Any]) -> str:
    try:
        proc = _run(["pmset", "displaysleepnow"], timeout=SUBPROCESS_TIMEOUT)
        if proc.returncode == 0:
            return "Display sleeping."
        return "Couldn't sleep the display: %s" % (proc.stderr or "").strip()
    except Exception as exc:
        return "Couldn't sleep the display: %s" % exc


def _md_to_html(title: str, content: str) -> str:
    """Tiny markdown-ish → HTML converter (headings, bold/italic, bullets)."""
    def inline(s: str) -> str:
        s = html.escape(s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
        s = re.sub(r"(?<!\*)\*([^*]+?)\*(?!\*)", r"<i>\1</i>", s)
        return s

    body: List[str] = []
    in_list = False
    for raw_line in content.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        is_bullet = stripped.startswith(("- ", "* ", "• "))
        if in_list and not is_bullet:
            body.append("</ul>")
            in_list = False
        if not stripped:
            continue
        if stripped.startswith("### "):
            body.append("<h3>%s</h3>" % inline(stripped[4:]))
        elif stripped.startswith("## "):
            body.append("<h2>%s</h2>" % inline(stripped[3:]))
        elif stripped.startswith("# "):
            body.append("<h1>%s</h1>" % inline(stripped[2:]))
        elif is_bullet:
            if not in_list:
                body.append("<ul>")
                in_list = True
            body.append("<li>%s</li>" % inline(stripped[2:].strip()))
        else:
            body.append("<p>%s</p>" % inline(stripped))
    if in_list:
        body.append("</ul>")

    return ("<!DOCTYPE html><html><head><meta charset='utf-8'>"
            "<title>%s</title>"
            "<style>body{font-family:'Helvetica Neue',Helvetica,sans-serif;"
            "font-size:12pt;line-height:1.5;} h1{font-size:20pt;} "
            "h2{font-size:16pt;} h3{font-size:13pt;}</style></head><body>"
            "<h1>%s</h1>%s</body></html>"
            % (html.escape(title), html.escape(title), "".join(body)))


def _safe_filename(title: str) -> str:
    name = re.sub(r"[^\w\s\-]", "", title).strip()
    name = re.sub(r"\s+", " ", name)
    return name[:60] or "Document"


def _tool_create_document(args: Dict[str, Any]) -> str:
    title = _as_str(args.get("title")) or "Document"
    content = _as_str(args.get("content"))
    fmt = (_as_str(args.get("format")) or "docx").lower().lstrip(".")
    if fmt not in ("docx", "rtf", "txt"):
        fmt = "docx"
    open_after = True if args.get("open_after") is None \
        else _as_bool(args.get("open_after"))
    if not content:
        return "Give me the content the document should contain."

    docs_dir = os.path.expanduser("~/Documents")
    try:
        os.makedirs(docs_dir, exist_ok=True)
    except OSError as exc:
        return "Couldn't access ~/Documents: %s" % exc

    base = _safe_filename(title)
    path = os.path.join(docs_dir, "%s.%s" % (base, fmt))
    n = 2
    while os.path.exists(path):
        path = os.path.join(docs_dir, "%s %d.%s" % (base, n, fmt))
        n += 1

    try:
        if fmt == "txt":
            with open(path, "w", encoding="utf-8") as f:
                f.write(title + "\n\n" + content + "\n")
        else:
            html_doc = _md_to_html(title, content)
            with tempfile.NamedTemporaryFile("w", suffix=".html",
                                             delete=False,
                                             encoding="utf-8") as tmp:
                tmp.write(html_doc)
                tmp_path = tmp.name
            try:
                proc = _run(["textutil", "-convert", fmt, tmp_path,
                             "-output", path], timeout=15)
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            if proc.returncode != 0 or not os.path.exists(path):
                return "Document conversion failed: %s" \
                    % ((proc.stderr or "").strip() or "textutil error")
    except Exception as exc:
        return "Couldn't create the document: %s" % exc

    note = "Created %s" % path
    if open_after:
        try:
            _run(["open", path], timeout=SUBPROCESS_TIMEOUT)
            note += " and opened it."
        except Exception:
            note += " (couldn't auto-open it)."
    else:
        note += "."
    return note


def _resolve_ddg_href(href: str) -> str:
    """DuckDuckGo links are often //duckduckgo.com/l/?uddg=<real-url>."""
    if not href:
        return ""
    try:
        if href.startswith("//"):
            href = "https:" + href
        qs = parse_qs(urlparse(href).query)
        if qs.get("uddg"):
            return qs["uddg"][0]
        return href
    except Exception:
        return href


def _google_api_search(query: str) -> List[str]:
    """Official Google Custom Search API — used only when the user has
    set YASUMI_GOOGLE_API_KEY and YASUMI_GOOGLE_CX. [] otherwise."""
    key = os.environ.get("YASUMI_GOOGLE_API_KEY", "").strip()
    cx = os.environ.get("YASUMI_GOOGLE_CX", "").strip()
    if not key or not cx:
        return []
    r = requests.get("https://www.googleapis.com/customsearch/v1",
                     params={"key": key, "cx": cx, "q": query, "num": 5},
                     timeout=4)
    if r.status_code >= 400:
        return []
    lines: List[str] = []
    for item in (r.json().get("items") or [])[:5]:
        title = _as_str(item.get("title"))
        url = _as_str(item.get("link"))
        if not title or not url:
            continue
        lines.append("%d. %s\n   %s\n   %s"
                     % (len(lines) + 1, title, url,
                        _as_str(item.get("snippet"))[:220]))
    return lines


def _startpage_search(query: str) -> List[str]:
    """Google's results via Startpage (google.com itself now refuses
    JS-less clients). [] on any failure — caller falls back to DDG."""
    r = requests.get("https://www.startpage.com/sp/search",
                     params={"query": query},
                     headers={"User-Agent": BROWSER_UA,
                              "Accept-Language": "en-US,en;q=0.9"},
                     timeout=4)
    if r.status_code >= 400:
        return []
    soup = BeautifulSoup(r.text, "html.parser")

    lines: List[str] = []
    seen: set = set()
    for block in soup.select(".result"):
        a = block.select_one("a[data-testid='gl-title-link']")
        if a is None:  # markup drift: first non-favicon link with text
            for cand in block.find_all("a"):
                if cand.get_text(strip=True) \
                        and "favicon" not in " ".join(cand.get("class") or []):
                    a = cand
                    break
        if a is None:
            continue
        url = a.get("href", "")
        title = a.get_text(" ", strip=True)
        if not url.startswith("http") or not title or url in seen:
            continue
        seen.add(url)
        sn = block.select_one("p")
        snippet = sn.get_text(" ", strip=True)[:220] if sn else ""
        lines.append("%d. %s\n   %s\n   %s"
                     % (len(lines) + 1, title, url, snippet))
        if len(lines) >= 5:
            break
    return lines


def _ddg_search(query: str) -> List[str]:
    """DuckDuckGo HTML results as formatted lines. [] on any failure."""
    r = requests.post("https://html.duckduckgo.com/html/",
                      data={"q": query},
                      headers={"User-Agent": USER_AGENT}, timeout=4)
    if r.status_code >= 400:
        return []
    soup = BeautifulSoup(r.text, "html.parser")

    lines: List[str] = []
    for div in soup.select("div.result"):
        a = div.select_one("a.result__a")
        if a is None:
            continue
        title = a.get_text(" ", strip=True)
        url = _resolve_ddg_href(a.get("href", ""))
        sn = div.select_one("a.result__snippet") or div.select_one("div.result__snippet")
        snippet = sn.get_text(" ", strip=True)[:220] if sn else ""
        lines.append("%d. %s\n   %s\n   %s"
                     % (len(lines) + 1, title, url, snippet))
        if len(lines) >= 5:
            break
    return lines


def _tool_web_search(args: Dict[str, Any]) -> str:
    query = _as_str(args.get("query"))
    if not query:
        return "Give me something to search for."
    if not device.is_online():
        return ("The machine is offline — web search needs internet. "
                "Everything on-device (math, files, apps, documents, "
                "device info) still works.")
    for engine in (_google_api_search, _ddg_search, _startpage_search):
        try:
            lines = engine(query)
        except requests.RequestException:
            continue
        except Exception:
            continue
        if lines:
            return "\n".join(lines)
    return ("No results parsed for '%s' — every search engine "
            "failed or blocked the request." % query)


def _tool_read_webpage(args: Dict[str, Any], timeout: int = 12) -> str:
    url = _as_str(args.get("url"))
    if not url:
        return "Give me a URL to read."
    if not device.is_online():
        return ("The machine is offline — reading web pages needs internet. "
                "Everything on-device (math, files, apps, documents, "
                "device info) still works.")
    if "://" not in url:
        url = "https://" + url
    try:
        r = requests.get(url, headers={"User-Agent": USER_AGENT},
                         timeout=timeout)
        if r.status_code >= 400:
            return "Couldn't read %s (HTTP %d)." % (url, r.status_code)
        ctype = (r.headers.get("content-type") or "").lower()
        if ctype and "html" not in ctype and "xml" not in ctype \
                and not ctype.startswith("text/"):
            return "%s isn't a readable page (content type: %s)." \
                % (url, ctype.split(";")[0])
        soup = BeautifulSoup(r.text, "html.parser")
    except requests.RequestException as exc:
        return "Couldn't fetch %s — network problem: %s" % (url, exc)
    except Exception as exc:
        return "Couldn't read %s: %s" % (url, exc)

    try:
        for tag in soup(["script", "style", "nav", "header", "footer",
                         "noscript"]):
            tag.decompose()
        title = soup.title.get_text(" ", strip=True) if soup.title else url
        text = " ".join(soup.get_text(" ", strip=True).split())
        if not text:
            return "%s had no readable text." % url
        return "%s\n\n%s" % (title, text[:4000])
    except Exception as exc:
        return "Couldn't parse %s: %s" % (url, exc)


def _tool_open_url(args: Dict[str, Any]) -> str:
    url = _as_str(args.get("url"))
    if not url:
        return "Give me a URL to open."
    if not device.is_online():
        return ("The machine is offline — I can't open URLs right now. "
                "On-device tools are still available.")
    if "://" not in url:
        url = "https://" + url
    try:
        if native.open_url(url):
            return "Opened %s natively in your browser." % url
            
        proc = _run(["open", url], timeout=SUBPROCESS_TIMEOUT)
        if proc.returncode == 0:
            return "Opened %s in your browser." % url
        return "Couldn't open %s: %s" % (url, (proc.stderr or "").strip())
    except Exception as exc:
        return "Couldn't open %s: %s" % (url, exc)


def _tool_play_youtube(args: Dict[str, Any]) -> str:
    query = _as_str(args.get("query"))
    if not query:
        return "Give me a search query or topic to play on YouTube."
    if not device.is_online():
        return ("The machine is offline — YouTube requires internet. "
                "I can still control local apps and files.")
    try:
        import pywhatkit
        pywhatkit.playonyt(query)
        return f"Playing '{query}' on YouTube."
    except ImportError:
        import webbrowser
        from urllib.parse import quote
        url = f"https://www.youtube.com/results?search_query={quote(query)}"
        webbrowser.open(url)
        return f"pywhatkit is not installed, opened YouTube search for '{query}' instead."
    except Exception as exc:
        return f"Couldn't play on YouTube: {exc}"


def _tool_run_python(args: Dict[str, Any]) -> str:
    script = _as_str(args.get("script"))
    if not script:
        return "Give me a Python script to run."
    if _dry_run():
        return f"[dry-run] would run Python script:\n{script[:50]}..."
    
    import tempfile
    with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
        f.write(script)
        temp_path = f.name
        
    try:
        proc = subprocess.run(["python3", temp_path],
                              capture_output=True, text=True, timeout=60)
        out = (proc.stdout or "").strip()[:4000]
        err = (proc.stderr or "").strip()[:4000]
        if proc.returncode != 0:
            return f"Python script failed (code {proc.returncode}):\n{err}"
        return out if out else "Script ran successfully with no output."
    except subprocess.TimeoutExpired:
        return "Python script timed out after 60s."
    except Exception as exc:
        return f"Couldn't run Python script: {exc}"
    finally:
        try:
            os.remove(temp_path)
        except Exception:
            pass

def _tool_read_system_logs(args: Dict[str, Any]) -> str:
    query = _as_str(args.get("query", ""))
    try:
        minutes = int(args.get("minutes", 10))
    except Exception:
        minutes = 10
        
    if _dry_run():
        return f"[dry-run] would read system logs for past {minutes} minutes"
        
    cmd = ["log", "show", "--style", "syslog", "--last", f"{minutes}m"]
    if query:
        cmd.extend(["--predicate", f'eventMessage CONTAINS "{query}"'])
        
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            return f"Couldn't read system logs: {proc.stderr}"
        out = proc.stdout.strip()
        if not out:
            return "No logs found matching those criteria."
        if len(out) > 4000:
            out = "(Truncated to last 4000 chars)\\n" + out[-4000:]
        return out
    except Exception as exc:
        return f"Couldn't read system logs: {exc}"

def _tool_run_shell(args: Dict[str, Any]) -> str:
    command = _as_str(args.get("command"))
    if not command:
        return "Give me a shell command to run."
        
    forbidden_tokens = ["rm -rf /", "mkfs", "dd if=", "> /dev", "chmod -R 777 /"]
    if any(t in command for t in forbidden_tokens):
        return "Access denied: Command blocked by security safeguards."
        
    try:
        proc = subprocess.run(command, shell=True, capture_output=True,
                              text=True, timeout=20)
    except subprocess.TimeoutExpired:
        return "Command timed out after 20s: %s" % command
    except Exception as exc:
        return "Command failed to start: %s" % exc
    out = (proc.stdout or "").strip()[:1500]
    err = (proc.stderr or "").strip()[:1500]
    parts = ["exit code %d" % proc.returncode]
    if out:
        parts.append("stdout:\n" + out)
    if err:
        parts.append("stderr:\n" + err)
    if not out and not err:
        parts.append("(no output)")
    return "\n".join(parts)

def _tool_run_cpp(args: Dict[str, Any]) -> str:
    code = _as_str(args.get("code"))
    if not code:
        return "Give me C++ code to compile and run."
    
    import uuid
    work_dir = os.path.expanduser("~/Library/Application Support/Yasumi/cpp_workloads")
    os.makedirs(work_dir, exist_ok=True)
    
    uid = uuid.uuid4().hex[:8]
    cpp_path = os.path.join(work_dir, f"work_{uid}.cpp")
    bin_path = os.path.join(work_dir, f"work_{uid}.out")
    
    with open(cpp_path, "w", encoding="utf-8") as f:
        f.write(code)
        
    try:
        comp_cmd = ["clang++", "-O3", "-std=c++17", "-o", bin_path, cpp_path]
        comp_proc = subprocess.run(comp_cmd, capture_output=True, text=True, timeout=15)
        
        if comp_proc.returncode != 0:
            return "C++ Compilation failed:\n" + (comp_proc.stderr or "").strip()
            
        exec_proc = subprocess.run([bin_path], capture_output=True, text=True, timeout=30)
        
        if os.path.exists(cpp_path): os.remove(cpp_path)
        if os.path.exists(bin_path): os.remove(bin_path)
        
        out = (exec_proc.stdout or "").strip()[:3000]
        err = (exec_proc.stderr or "").strip()[:3000]
        parts = ["execution exit code %d" % exec_proc.returncode]
        if out: parts.append("stdout:\n" + out)
        if err: parts.append("stderr:\n" + err)
        if not out and not err: parts.append("(no output)")
        return "\n".join(parts)
    except subprocess.TimeoutExpired:
        return "C++ Execution timed out after 30s. Either an infinite loop or an extremely heavy workload."
    except Exception as exc:
        return "C++ Pipeline Error: %s" % exc

def _tool_cyber_analyst_dispatch(args: Dict[str, Any], config: Dict[str, Any]) -> str:
    target_path = _as_str(args.get("target_path"))
    query = _as_str(args.get("query"))
    if not target_path or not query:
        return "Missing target_path or query for Cyber Analyst."
    
    from core.cyber_analyst import analyze_cyber_asset
    return analyze_cyber_asset(target_path, query, config)

def _tool_autonomous_agent_dispatch(args: Dict[str, Any], config: Dict[str, Any], llm) -> str:
    goal = _as_str(args.get("goal"))
    if not goal:
        return "Missing goal for Autonomous Agent."
    # dry_run=True → rehearse (plan every step, run nothing). Default is live
    # execution: the tool is gated once at entry (Allow/Deny on the goal), and
    # a destructive-command blocklist screens every step.
    dry = _as_bool(args.get("dry_run")) if args.get("dry_run") is not None else None
    from core.autonomous_agent import run_autonomous_loop
    return run_autonomous_loop(goal, config, llm, dry_run=dry)

def _pwsh_path() -> str:
    """Absolute path to the pwsh binary, or "" if not installed."""
    for p in ("/usr/local/bin/pwsh", "/opt/homebrew/bin/pwsh",
              "/usr/bin/pwsh"):
        if os.path.exists(p):
            return p
    try:
        proc = _run(["which", "pwsh"])
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except Exception:
        pass
    return ""


def _tool_run_powershell(args: Dict[str, Any]) -> str:
    script = _as_str(args.get("script")) or _as_str(args.get("command"))
    if not script:
        return "Give me a PowerShell script to run."
    pwsh = _pwsh_path()
    if not pwsh:
        return ("PowerShell (pwsh) isn't installed on this Mac. Install it "
                "with `brew install --cask powershell`, then try again. "
                "For plain macOS shell commands use run_shell instead.")
    try:
        proc = subprocess.run([pwsh, "-NoProfile", "-NonInteractive",
                               "-Command", script],
                              capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        return "PowerShell timed out after 600s."
    except Exception as exc:
        return "PowerShell failed to start: %s" % exc
    out = (proc.stdout or "").strip()[:10000]
    err = (proc.stderr or "").strip()[:10000]
    parts = ["exit code %d" % proc.returncode]
    if out:
        parts.append("output:\n" + out)
    if err:
        parts.append("errors:\n" + err)
    if not out and not err:
        parts.append("(no output)")
    return "\n".join(parts)


def _search_urls(query: str) -> List[Any]:
    """(title, url) pairs from the first engine that returns results.
    Reuses the same engines as web_search; parses their formatted lines."""
    for engine in (_google_api_search, _ddg_search, _startpage_search):
        try:
            lines = engine(query)
        except Exception:
            continue
        if not lines:
            continue
        pairs: List[Any] = []
        for block in lines:
            title, url = "", ""
            for ln in block.split("\n"):
                s = ln.strip()
                if s and s[0].isdigit() and ". " in s:
                    title = s.split(". ", 1)[1]
                elif s.startswith("http"):
                    url = s
            if url:
                pairs.append((title or url, url))
        if pairs:
            return pairs
    return []


def _tool_index_documents(args: Dict[str, Any]) -> str:
    """Build the model-free BM25 index over local folders (core/rag.py)."""
    raw = _as_str(args.get("paths") or args.get("path"))
    if not raw:
        return ("Give me one or more folders/files to index, e.g. "
                "'~/Documents/notes'.")
    paths = [p.strip() for p in re.split(r"[,;\n]+", raw) if p.strip()]
    data_dir = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "data")
    try:
        from core import rag
    except Exception as exc:
        return "RAG unavailable: %s" % exc
    st = rag.index(paths, data_dir)
    if not st.chunks:
        return ("Indexed nothing from %s — no readable text files found."
                % ", ".join(paths))
    return ("Indexed %d file(s) into %d searchable passages in %.1fs. I can "
            "now quote answers straight out of them, with no model needed."
            % (st.files, st.chunks, st.seconds))


def _tool_search_documents(args: Dict[str, Any]) -> str:
    """Search the indexed documents and return verbatim passages."""
    q = _as_str(args.get("query") or args.get("q"))
    if not q:
        return "What should I search your documents for?"
    data_dir = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "data")
    try:
        from core import rag
    except Exception as exc:
        return "RAG unavailable: %s" % exc
    hits = rag.search(q, data_dir, k=4)
    if not hits:
        return ("Nothing in your indexed documents matches that. (Index a "
                "folder first with index_documents if you haven't.)")
    out = ["Passages from your documents (verbatim):"]
    for h in hits:
        out.append("\n— %s\n%s" % (os.path.basename(h.source), h.text[:500]))
    return "\n".join(out)


def _tool_play_received_video(args: Dict[str, Any]) -> str:
    """Open a conversation and play the latest video the other person sent."""
    service = (_as_str(args.get("service")) or "instagram").lower()
    person = _as_str(args.get("person") or args.get("from") or args.get("who"))
    try:
        from core import inbox
    except Exception as exc:
        return "Video player unavailable: %s" % exc
    r = inbox.play_video(service, person=person, open_thread=bool(person))
    if r.get("ok"):
        return ("Playing the video from %s on %s (%.0fs of %.0fs)."
                % (person or "that chat", service,
                   r.get("position", 0), r.get("duration", 0)))
    return r.get("error", "Couldn't play that video.")


def _tool_solve_problem(args: Dict[str, Any], llm=None) -> str:
    """Multi-step EXACT solving: the model plans, mathkit computes."""
    problem = _as_str(args.get("problem") or args.get("question")
                      or args.get("text"))
    if not problem:
        return "Give me the problem to work through."
    try:
        from core import solver
    except Exception as exc:
        return "Solver unavailable: %s" % exc
    sol = solver.solve(problem, llm)
    if not sol.steps and sol.note:
        return sol.note
    return sol.render()


def _tool_play_roblox(args: Dict[str, Any]) -> str:
    """Find the right Roblox experience and launch it."""
    q = _as_str(args.get("game") or args.get("query") or args.get("name"))
    if not q:
        return "Which Roblox game should I open?"
    try:
        from core import gaming
    except Exception as exc:
        return "Roblox launcher unavailable: %s" % exc
    if _dry_run():
        f = gaming.roblox_search(q, limit=1)
        top = (f.get("results") or [{}])[0]
        return ("[dry-run] would launch %r (%s players)."
                % (top.get("name"), top.get("players")))
    r = gaming.roblox_play(q)
    if r.get("ambiguous"):
        opts = "\n".join("• %s — %s players" % (x["name"], f"{x['players']:,}")
                         for x in r["results"])
        return "%s\n%s\nWhich one?" % (r["error"], opts)
    if not r.get("ok"):
        return r.get("error", "Couldn't launch that Roblox game.")
    t = r["launched"]
    return ("Launching %s in Roblox — %s players online right now."
            % (t["name"], f"{t['players']:,}"))


def _tool_play_geometry_dash(args: Dict[str, Any]) -> str:
    level = _as_str(args.get("level") or args.get("name"))
    try:
        from core import gaming
    except Exception as exc:
        return "Launcher unavailable: %s" % exc
    if _dry_run():
        return "[dry-run] would open Geometry Dash and try to reach %r." % level
    r = gaming.geometry_dash_play(level)
    if not r.get("ok"):
        return r.get("error", "Couldn't launch Geometry Dash.")
    out = "Geometry Dash: " + "; ".join(r["attempted"]) + "."
    if r.get("unverified"):
        out += " " + r["note"]
    if r.get("screenshot"):
        out += " Screenshot: %s" % r["screenshot"]
    return out


def _tool_control_playback(args: Dict[str, Any]) -> str:
    """Play/pause/stop/seek a video already open in Chrome."""
    action = (_as_str(args.get("action")) or "play").lower()
    at = _as_str(args.get("at") or args.get("timestamp") or args.get("time"))
    site = (_as_str(args.get("site")) or "youtube.com").lower()
    if "." not in site:
        site = site + ".com"
    try:
        from core import playback
    except Exception as exc:
        return "Playback control unavailable: %s" % exc
    r = playback.control(action, at, site)
    if not r.get("ok"):
        return r.get("error", "Couldn't control playback.")
    pos = playback._fmt(r.get("position", 0))
    dur = playback._fmt(r.get("duration", 0))
    state = "paused" if r.get("paused") else "playing"
    return "%s — now %s at %s of %s." % (r.get("title") or "Video", state, pos, dur)


def _tool_can_i_control(args: Dict[str, Any]) -> str:
    """Honest answer about whether an app can be driven from inside."""
    try:
        from core import playback
    except Exception as exc:
        return "Unavailable: %s" % exc
    c = playback.can_control(_as_str(args.get("target")))
    return "%s — %s" % (str(c["supported"]).upper(), c["note"])


def _tool_market_sentiment(args: Dict[str, Any]) -> str:
    """News + trader sentiment for a ticker or market topic."""
    sym = _as_str(args.get("symbol") or args.get("ticker")).upper()
    topic = _as_str(args.get("topic") or args.get("query"))
    if not sym and not topic:
        topic = "stock market today"
    if not device.is_online():
        return ("The machine is offline — market sentiment requires internet. "
                "I can still help you with everything on-device.")
    try:
        from core import market_pulse
    except Exception as exc:
        return "Market sentiment unavailable: %s" % exc
    return market_pulse.summarize(market_pulse.pulse(sym, topic))


def _tool_read_messages(args: Dict[str, Any]) -> str:
    """Latest message in each conversation, or the open thread."""
    service = (_as_str(args.get("service")) or "instagram").lower()
    limit = _as_int(args.get("limit"), 8) or 8
    thread = _as_bool(args.get("thread"))
    try:
        from core import inbox
    except Exception as exc:
        return "Inbox reader unavailable: %s" % exc
    if service in ("imessage", "messages", "sms"):
        r = inbox.read_imessage(limit)
        if not r.get("ok"):
            return r.get("error", "Couldn't read Messages.")
        return "Recent iMessages:\n" + "\n".join(
            "• %s — %s  (%s)" % (m["from"], m["text"][:120], m["when"])
            for m in r["messages"])
    if thread:
        r = inbox.read_web_thread(service, limit)
        if not r.get("ok"):
            return r.get("error", "Couldn't read that conversation.")
        return ("Open %s conversation (most recent last):\n" % service
                + "\n".join("  " + l[:160] for l in r["lines"]))
    r = inbox.read_web(service, limit)
    if not r.get("ok"):
        return r.get("error", "Couldn't read that inbox.")
    lines = []
    for c in r["conversations"]:
        lines.append("• %s — %s  (%s)%s" % (
            c["name"], (c["preview"] or "(no preview)")[:130], c["time"],
            "  [UNREAD]" if c.get("unread") else ""))
    return "Latest on %s:\n%s" % (service, "\n".join(lines))


def _tool_read_notifications(args: Dict[str, Any]) -> str:
    limit = _as_int(args.get("limit"), 12) or 12
    try:
        from core import inbox
    except Exception as exc:
        return "Notification reader unavailable: %s" % exc
    r = inbox.read_notifications(limit)
    if not r.get("ok"):
        return r.get("error", "Couldn't read notifications.")
    if not r["notifications"]:
        return "No recent notifications."
    return "Recent notifications:\n" + "\n".join(
        "• [%s] %s %s (%s)" % (n["app"].split(".")[-1], n["title"],
                               ("— " + n["body"]) if n["body"] else "",
                               n["when"])
        for n in r["notifications"])


def _tool_answer_online(args: Dict[str, Any]) -> str:
    """Search the web and read the top result(s) so the model can answer
    from live text — all in the background, no browser window opened."""
    query = _as_str(args.get("query"))
    if not query:
        return "Give me something to look up."
    if not device.is_online():
        return ("The machine is offline — I can't reach the web right now. "
                "On-device abilities (math, files, apps, device info) still "
                "work.")
    pairs = _search_urls(query)
    if not pairs:
        return ("No search results for '%s' — every engine failed or "
                "blocked the request." % query)
    blocks: List[str] = ["Search results for '%s':" % query]
    for i, (title, url) in enumerate(pairs[:5], 1):
        blocks.append("%d. %s — %s" % (i, title, url))
    # read the top result(s) so the answer is grounded in real page text,
    # not the model's memory. The search snippets above already carry the
    # gist, so ONE good page read is usually enough — we stop there for
    # speed and only try a 2nd page if the 1st failed. A tight wall-clock
    # budget keeps a slow page from stalling the reply.
    read_ok = 0
    deadline = time.time() + 14
    for title, url in pairs[:2]:
        if time.time() > deadline:
            break
        page = _tool_read_webpage({"url": url}, timeout=8)
        if page and not page.startswith(("Couldn't", "No results")):
            blocks.append("\n--- from %s ---\n%s" % (url, page[:2200]))
            read_ok += 1
        if read_ok >= 1:
            break
    if read_ok == 0:
        blocks.append("\n(Could not open the pages themselves — answer from "
                      "the result titles/snippets above and say the sources "
                      "were unreachable.)")
    blocks.append("\nAnswer the user's question using ONLY the material "
                  "above. Cite the source. If it isn't answered here, say so "
                  "rather than guessing.")
    return "\n".join(blocks)


_APPLESCRIPT_TIMEOUT = 20


def _tool_run_applescript(args: Dict[str, Any]) -> str:
    script = _as_str(args.get("script"))
    if not script:
        return ("Give me the AppleScript to run — e.g. 'tell application "
                "\"Notes\" to make new note with properties {body:\"Hi\"}'.")
    try:
        proc = subprocess.run(["osascript", "-e", script],
                              capture_output=True, text=True,
                              timeout=_APPLESCRIPT_TIMEOUT)
    except subprocess.TimeoutExpired:
        return "AppleScript timed out after %ds." % _APPLESCRIPT_TIMEOUT
    except Exception as exc:
        return "Couldn't run AppleScript: %s" % exc
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if proc.returncode != 0:
        return "AppleScript error: %s" % (err or "unknown error (exit %d)"
                                          % proc.returncode)
    return out if out else "Done."


_PANE_URLS = {
    "general": "com.apple.systempreferences.GeneralSettings",
    "appearance": "com.apple.Appearance-Settings.extension",
    "displays": "com.apple.Displays-Settings.extension",
    "sound": "com.apple.Sound-Settings.extension",
    "network": "com.apple.Network-Settings.extension",
    "wifi": "com.apple.wifi-settings-extension",
    "bluetooth": "com.apple.BlueTooth-Settings.extension",
    "notifications": "com.apple.Notifications-Settings.extension",
    "focus": "com.apple.Focus-Settings.extension",
    "battery": "com.apple.Battery-Settings.extension",
    "wallpaper": "com.apple.Wallpaper-Settings.extension",
    "keyboard": "com.apple.Keyboard-Settings.extension",
    "trackpad": "com.apple.Trackpad-Settings.extension",
    "privacy": "com.apple.settings.PrivacySecurity.extension",
    "accessibility": "com.apple.Accessibility-Settings.extension",
}


def _wifi_device() -> str:
    proc = _run(["networksetup", "-listallhardwareports"])
    if proc.returncode != 0:
        return ""
    grab = False
    for line in (proc.stdout or "").splitlines():
        if "Wi-Fi" in line:
            grab = True
        elif grab and line.strip().startswith("Device:"):
            return line.split(":", 1)[1].strip()
    return ""


def _bt_tool() -> str:
    """Path to blueutil (the only reliable BT-toggle CLI), or "" if absent."""
    for p in ("/opt/homebrew/bin/blueutil", "/usr/local/bin/blueutil"):
        if os.path.exists(p):
            return p
    try:
        proc = _run(["which", "blueutil"])
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except Exception:
        pass
    return ""


def _tool_set_system_setting(args: Dict[str, Any]) -> str:
    setting = _as_str(args.get("setting")).strip().lower().replace(" ", "_")
    value = _as_str(args.get("value")).strip().lower()
    if _dry_run():
        return "[dry-run] would set %s%s." % (
            setting, (" = " + value) if value else "")

    if setting in ("dark_mode", "appearance_mode", "light_mode"):
        # normalize phrasing FIRST ("true"/"enable"/"dark" → on), then
        # invert for light_mode — an unrecognized value must not silently
        # flip the appearance the wrong way
        alias = {"on": "on", "true": "on", "dark": "on", "enable": "on",
                 "enabled": "on", "yes": "on", "1": "on",
                 "off": "off", "false": "off", "light": "off",
                 "disable": "off", "disabled": "off", "no": "off", "0": "off",
                 "toggle": "toggle", "switch": "toggle", "": "toggle"}.get(value)
        if alias is None:
            return ("For dark_mode I understand on/off/dark/light/toggle "
                    "— got '%s'." % value)
        if setting == "light_mode":   # "turn on light mode" == dark off
            alias = {"on": "off", "off": "on"}.get(alias, alias)
        target = {"on": "true", "off": "false"}.get(alias, "not dark mode")
        proc = _osascript(
            'tell application "System Events" to tell appearance '
            "preferences to set dark mode to " + target)
        if proc.returncode != 0:
            return ("Couldn't change appearance: %s (System Events "
                    "automation permission may be needed)"
                    % (proc.stderr or "").strip())
        check = _osascript('tell application "System Events" to tell '
                           "appearance preferences to get dark mode")
        now = (check.stdout or "").strip()
        return "Appearance is now %s." % ("dark" if now == "true" else "light")

    if setting in ("wifi", "wi-fi", "wifi_power"):
        if value not in ("on", "off"):
            return "Tell me whether Wi-Fi should go 'on' or 'off'."
        dev = _wifi_device()
        if not dev:
            return "Couldn't find the Wi-Fi device on this Mac."
        proc = _run(["networksetup", "-setairportpower", dev, value])
        if proc.returncode != 0:
            return "Couldn't switch Wi-Fi %s: %s" % (
                value, (proc.stderr or proc.stdout or "").strip())
        return "Wi-Fi is now %s." % value

    if setting in ("bluetooth", "bt"):
        if value not in ("on", "off"):
            return "Tell me whether Bluetooth should go 'on' or 'off'."
        bt = _bt_tool()
        if bt:
            proc = _run([bt, "--power", "1" if value == "on" else "0"])
            if proc.returncode == 0:
                return "Bluetooth is now %s." % value
            return "Couldn't switch Bluetooth %s: %s" % (
                value, (proc.stderr or proc.stdout or "").strip())
        _run(["open", "x-apple.systempreferences:" + _PANE_URLS["bluetooth"]])
        return ("macOS has no built-in Bluetooth toggle command, and "
                "`blueutil` isn't installed (add it with `brew install "
                "blueutil` for one-command control). I've opened the "
                "Bluetooth pane so it's one click to turn %s." % value)

    if setting == "airdrop":
        # AirDrop needs both Wi-Fi and Bluetooth on; turn them on, then
        # open the AirDrop window so the user can share right away
        steps = []
        dev = _wifi_device()
        if dev and _run(["networksetup", "-setairportpower", dev,
                         "on"]).returncode == 0:
            steps.append("Wi-Fi on")
        bt = _bt_tool()
        if bt and _run([bt, "--power", "1"]).returncode == 0:
            steps.append("Bluetooth on")
        elif not bt:
            _run(["open", "x-apple.systempreferences:"
                  + _PANE_URLS["bluetooth"]])
            steps.append("opened Bluetooth pane (install `blueutil` to "
                         "toggle it directly)")
        _run(["open", "-a", "Finder",
              "/System/Library/CoreServices/Finder.app"])
        _osascript('tell application "Finder" to activate\n'
                   'tell application "System Events" to keystroke "R" '
                   'using {command down, shift down}')
        steps.append("opened AirDrop")
        return "AirDrop-ready: " + ", ".join(steps) + "."

    if setting in ("mute", "unmute", "sound_mute"):
        muted = setting != "unmute" and value not in ("off", "false", "no")
        proc = _osascript("set volume %s output muted"
                          % ("with" if muted else "without"))
        if proc.returncode != 0:
            return "Couldn't change mute state."
        return "Sound is now %s." % ("muted" if muted else "unmuted")

    if setting in ("brightness", "screen_brightness"):
        direction = value or "up"
        if direction not in ("up", "down"):
            return "Brightness here works in steps: value 'up' or 'down'."
        key_code = 144 if direction == "up" else 145
        steps = _as_int(args.get("steps"), 4)
        steps = max(1, min(steps, 16))
        proc = _osascript(
            'tell application "System Events" to repeat %d times\n'
            "key code %d\nend repeat" % (steps, key_code))
        if proc.returncode != 0:
            return ("Couldn't press the brightness keys (Accessibility "
                    "permission needed): %s" % (proc.stderr or "").strip())
        return "Brightness nudged %s by %d steps." % (direction, steps)

    if setting in ("do_not_disturb", "dnd"):
        _run(["open", "x-apple.systempreferences:" + _PANE_URLS["focus"]])
        return ("macOS gives no scriptable switch for Do Not Disturb — "
                "I've opened Focus settings so it's one click away.")

    if setting in ("night_shift", "true_tone"):
        _run(["open", "x-apple.systempreferences:" + _PANE_URLS["displays"]])
        return ("macOS gives no scriptable switch for %s — I've opened "
                "Display settings so it's one click away."
                % setting.replace("_", " ").title())

    if setting in ("open_pane", "settings_pane", "pane"):
        pane = value.replace(" ", "_")
        url = _PANE_URLS.get(pane)
        if url:
            proc = _run(["open", "x-apple.systempreferences:" + url])
            if proc.returncode == 0:
                return "Opened System Settings → %s." % pane.replace("_", " ")
        _run(["open", "-a", "System Settings"])
        return ("Opened System Settings%s." %
                ("" if not pane else " (no direct pane for '%s')" % pane))

    return ("I can set: dark_mode (on/off/toggle), wifi (on/off), bluetooth "
            "(on/off), airdrop (turns on Wi-Fi+Bluetooth and opens AirDrop), "
            "mute/unmute, brightness (up/down + steps), or open_pane (%s). "
            "For anything else use run_applescript or run_shell."
            % ", ".join(sorted(_PANE_URLS)))


# communications — email + messaging, with contact resolution
# Safety model: a message/email is a hard-to-undo, outward-facing action.
# By default these tools PRE-FILL a visible compose window addressed to the
# resolved recipient and let the human hit send — the safe path that also
# lets the user verify who it's going to. Passing send=true asks for actual
# unattended sending, which the core (core/yasumi.py) routes through the
# Allow/Deny confirmation gate. A recipient is NEVER guessed silently: an
# ambiguous name returns the candidates for the user to choose.
_PHONE_RE = re.compile(r"^\+?[0-9][0-9 ()\-]{5,}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# a Contacts lookup shells out to osascript; when Contacts isn't authorized
# it blocks until the timeout, so keep the timeout short and cache the
# result per query for a minute — a model that calls the tool a few times
# in one turn then pays the wait at most once, not once per call
_CONTACTS_TIMEOUT = 6
_CONTACTS_CACHE: Dict[str, Any] = {}
_CONTACTS_TTL = 60.0
# when a Contacts query times out or is denied, back off from shelling out
# again for a while — otherwise every recipient in a multi-name request
# pays the full timeout. One list cell so the inner helper can mutate it.
_CONTACTS_DOWN_UNTIL = [0.0]
_CONTACTS_BACKOFF = 60.0


def _contacts_lookup(q: str) -> List[Dict[str, Any]]:
    """One Contacts query (name contains q). Cached; [] on miss/failure."""
    cached = _CONTACTS_CACHE.get(q.lower())
    if cached and (time.time() - cached[0]) < _CONTACTS_TTL:
        return cached[1]
    # Contacts recently timed out / was denied → don't shell out again, so a
    # request that names several people isn't N × the full timeout
    if time.time() < _CONTACTS_DOWN_UNTIL[0]:
        return []
    if len(_CONTACTS_CACHE) > 200:
        # keep the freshest ~100 rather than nuking the whole cache (which
        # would drop still-valid entries and force needless re-queries)
        now = time.time()
        fresh = sorted(
            ((k, v) for k, v in _CONTACTS_CACHE.items()
             if now - v[0] < _CONTACTS_TTL),
            key=lambda kv: kv[1][0], reverse=True)[:100]
        _CONTACTS_CACHE.clear()
        _CONTACTS_CACHE.update(dict(fresh))
    script = (
        'set out to ""\n'
        'tell application "Contacts"\n'
        '  repeat with p in (people whose name contains "%s")\n'
        '    set out to out & (name of p) & "|"\n'
        '    repeat with ph in phones of p\n'
        '      set out to out & (value of ph) & ";"\n'
        '    end repeat\n'
        '    set out to out & "|"\n'
        '    repeat with em in emails of p\n'
        '      set out to out & (value of em) & ";"\n'
        '    end repeat\n'
        '    set out to out & linefeed\n'
        '  end repeat\n'
        'end tell\n'
        'return out' % _esc(q))

    def _cache(res: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        _CONTACTS_CACHE[q.lower()] = (time.time(), res)
        return res

    try:
        proc = _osascript(script, timeout=_CONTACTS_TIMEOUT)
    except Exception:
        # timed out (dialog pending / hung) → back off, return fast next time
        _CONTACTS_DOWN_UNTIL[0] = time.time() + _CONTACTS_BACKOFF
        return _cache([])
    if proc.returncode != 0:
        # non-zero = Contacts automation denied (an empty match returns 0)
        _CONTACTS_DOWN_UNTIL[0] = time.time() + _CONTACTS_BACKOFF
        return _cache([])
    people: List[Dict[str, Any]] = []
    for line in (proc.stdout or "").splitlines():
        if "|" not in line:
            continue
        parts = line.split("|")
        name = parts[0].strip()
        phones = [p.strip() for p in (parts[1] if len(parts) > 1 else ""
                                      ).split(";") if p.strip()]
        emails = [e.strip() for e in (parts[2] if len(parts) > 2 else ""
                                      ).split(";") if e.strip()]
        if name:
            people.append({"name": name, "phones": phones, "emails": emails})
    return _cache(people)


def _resolve_contacts(query: str) -> List[Dict[str, Any]]:
    """Resolve a name/number/email to [{name, phones[], emails[]}].

    A phone/email passes straight through. A name is looked up in Contacts;
    if the FULL phrase misses (e.g. "Amma iphone 14 pro max" — the user
    tacked on a device label), it retries with just the leading name words,
    so the real contact is still found. Empty list = genuinely no match.
    """
    q = _as_str(query)
    if not q:
        return []
    if _PHONE_RE.match(q) or _EMAIL_RE.match(q):
        return [{"name": q, "phones": [q] if not _EMAIL_RE.match(q) else [],
                 "emails": [q] if _EMAIL_RE.match(q) else []}]
    hits = _contacts_lookup(q)
    if hits:
        return hits
    # narrow to the leading name words — "Amma iphone 14 pro max" → "Amma
    # iphone" → "Amma". Stop at the first query that matches someone.
    words = q.split()
    for n in range(min(2, len(words) - 1), 0, -1):
        sub = " ".join(words[:n])
        if len(sub) < 2:
            continue
        hits = _contacts_lookup(sub)
        if hits:
            return hits
    return []


def _gmail_compose_url(to: str, subject: str, body: str) -> str:
    from urllib.parse import quote
    return ("https://mail.google.com/mail/?view=cm&fs=1&to=%s&su=%s&body=%s"
            % (quote(to), quote(subject), quote(body)))


def _mail_compose_script(to: str, subject: str, body: str,
                         send: bool) -> str:
    """AppleScript that builds a Mail.app outgoing message (visible draft),
    optionally sending it. Strings are escaped for the AppleScript literal."""
    return (
        'tell application "Mail"\n'
        '  set newMsg to make new outgoing message with properties '
        '{subject:"%s", content:"%s", visible:true}\n'
        '  tell newMsg\n'
        '    make new to recipient at end of to recipients '
        'with properties {address:"%s"}\n'
        '  end tell\n'
        '  activate\n'
        '%s'
        'end tell' % (_esc(subject), _esc(body), _esc(to),
                      "  send newMsg\n" if send else ""))


def _tool_compose_email(args: Dict[str, Any]) -> str:
    to = _as_str(args.get("to"))
    subject = _as_str(args.get("subject"))
    body = _as_str(args.get("body") or args.get("message"))
    service = _as_str(args.get("service")).lower() or "mail"
    send = _as_bool(args.get("send"))
    if not to:
        return "Who should the email go to? I need a recipient address."
    if not _EMAIL_RE.match(to):
        # a name → resolve to an email via Contacts
        matches = _resolve_contacts(to)
        emailed = [m for m in matches if m["emails"]]
        if not emailed:
            return ("I couldn't find an email address for '%s' in Contacts. "
                    "Give me the address directly, e.g. name@example.com." % to)
        if len(emailed) > 1:
            listing = "; ".join("%s (%s)" % (m["name"], m["emails"][0])
                                for m in emailed[:6])
            return ("More than one contact matches '%s': %s. Tell me which "
                    "one and I'll compose it." % (to, listing))
        to = emailed[0]["emails"][0]

    if _dry_run():
        return ("[dry-run] would %s an email to %s via %s — subject: %s"
                % ("send" if send else "draft", to, service or "mail",
                   subject or "(none)"))

    if service in ("gmail", "google"):
        url = _gmail_compose_url(to, subject, body)
        proc = _run(["open", url])
        if proc.returncode == 0:
            return ("Opened a Gmail compose window to %s with the subject and "
                    "message filled in — review it and hit Send." % to)
        return "Couldn't open Gmail compose: %s" % (proc.stderr or "").strip()

    # default: Mail.app draft (or send, if the core already confirmed it)
    try:
        proc = _osascript(_mail_compose_script(to, subject, body, send),
                          timeout=15)
        err = proc.stderr if proc.returncode != 0 else None
    except Exception as exc:
        proc = None
        err = str(exc)
        
    if err:
        if not send:
            from urllib.parse import quote
            url = f"mailto:{quote(to)}?subject={quote(subject)}&body={quote(body)}"
            _run(["open", url])
            return ("AppleScript failed to automate Mail.app, but I opened a draft in your default "
                    "email client using a mailto link. Review it and hit Send.")
        return ("Couldn't compose the email: %s (Mail automation permission "
                "may be needed)" % err.strip())

    if send:
        return "Email sent to %s." % to
    return ("Drafted an email to %s in Mail with the subject and message "
            "ready — review it and hit Send." % to)


# messaging service → how to reach it
def _build_ig_request(args: Dict[str, Any]) -> str:
    """Rebuild a natural-language DM request from structured send_message
    args, so the Instagram matcher/driver gets the same rich input whether
    it was called directly or via send_message(service='instagram')."""
    to = _as_str(args.get("to") or args.get("recipient"))
    msg = _as_str(args.get("message") or args.get("text"))
    to_part = ("@" + to.lstrip("@")) if to else ""
    if to_part and msg:
        return "dm %s saying %s" % (to_part, msg)
    return (to_part + " " + msg).strip() or msg or to


def _tool_instagram_dm(args: Dict[str, Any], llm: Optional[Any] = None) -> str:
    """Find the intended person on Instagram web, type the DM and SEND it.

    Auto-send is the default. The safety comes from recipient resolution,
    not from a manual step: an ambiguous match stops and asks rather than
    guessing (see core/ig_match.best), and the send is verified afterwards
    (core/instagram._js_verify_sent) so a failure is never reported as a
    success. Pass send=false to type without sending."""
    request = _as_str(args.get("request") or args.get("message")
                      or args.get("text"))
    if not request:
        return ("Tell me who to DM and what to say, e.g. 'dm @john_doe hey' "
                "or 'message the account whose name has 200820 saying hi'.")
    # AUTO-SEND is the default: the user asked for the message to go without
    # a manual Enter. This is safe only because the recipient is never
    # guessed — ig_match.best() returns a match ONLY when it clears the
    # accept threshold AND beats the runner-up by a margin; anything
    # ambiguous returns stage="ambiguous" and stops before typing a single
    # character. Pass send=false to fall back to typing without sending.
    send = True
    if _dry_run():
        from core import ig_match
        chosen, ranked, target = ig_match.best(
            request, [c.get("username", "") for c in
                      (args.get("_candidates") or [])])
        who = chosen.username if chosen else (target.handle or "(will match "
                                              "against your DM list)")
        return ("[dry-run] would open Instagram web, find @%s from your "
                "followers/DMs, type \"%s\" and SEND it."
                % (who, target.message or "(ask for the message)"))
    try:
        from core.instagram import InstagramDriver
    except Exception as exc:
        return "Instagram driver unavailable: %s" % exc
    res = InstagramDriver().prepare_dm(request, send=send, injected_candidates=args.get("_candidates"), llm=llm)
    if res.candidates and res.stage == "ambiguous":
        lines = "\n".join(
            "• @%s  (%s)" % (c["username"], c.get("why") or "possible match")
            for c in res.candidates)
        return "%s\n%s\nSay which one and I'll type \"%s\" into that chat." % (
            res.message, lines, res.body or "your message")
    return res.message


def _tool_app_search(args: Dict[str, Any]) -> str:
    """Run a search / navigation inside Instagram, WhatsApp, or email."""
    app = _as_str(args.get("app"))
    query = _as_str(args.get("query") or args.get("q"))
    if not app:
        return ("Which app should I search — Instagram, WhatsApp, or email?")
    if _dry_run():
        return ("[dry-run] would open %s and search for \"%s\"."
                % (app, query or "(nothing given)"))
    try:
        from core.appnav import app_search
    except Exception as exc:
        return "App-search driver unavailable: %s" % exc
    return app_search(app, query)


def _tool_send_message(args: Dict[str, Any]) -> str:
    from urllib.parse import quote
    service = (_as_str(args.get("service")) or "imessage").lower()
    # Instagram gets the dedicated web driver (find person → type → stop),
    # not the old "just open the profile" path.
    if service in ("instagram", "insta", "ig"):
        return _tool_instagram_dm({
            "request": _build_ig_request(args), 
            "send": args.get("send"),
            "_candidates": args.get("_candidates")})
    to = _as_str(args.get("to") or args.get("recipient"))
    message = _as_str(args.get("message") or args.get("text"))
    send = _as_bool(args.get("send"))
    if not to:
        return "Who should I message?"
    if not message:
        return "What should the message say?"

    if service in ("imessage", "messages", "sms", "text"):
        handle = to
        if not (_PHONE_RE.match(to) or _EMAIL_RE.match(to)):
            matches = _resolve_contacts(to)
            withh = [m for m in matches if m["phones"] or m["emails"]]
            if not withh:
                return ("I couldn't find '%s' in Contacts. Give me their "
                        "number or Apple ID email." % to)
            if len(withh) > 1:
                listing = "; ".join(
                    "%s (%s)" % (m["name"],
                                 (m["phones"] + m["emails"])[0])
                    for m in withh[:6])
                return ("More than one contact matches '%s': %s. Tell me "
                        "which one." % (to, listing))
            handle = (withh[0]["phones"] + withh[0]["emails"])[0]
        if _dry_run():
            return ("[dry-run] would %s \"%s\" to %s on iMessage."
                    % ("send" if send else "confirm then send",
                       message, handle))
        if not send:
            return ("Ready to iMessage %s: \"%s\". Messages sends instantly "
                    "with no draft step, so confirm and I'll send it "
                    "(re-run with send=true)." % (handle, message))
        script = (
            'tell application "Messages"\n'
            '  set svc to 1st service whose service type = iMessage\n'
            '  send "%s" to buddy "%s" of svc\n'
            'end tell' % (_esc(message), _esc(handle)))
        try:
            proc = _osascript(script, timeout=15)
        except Exception as exc:
            return "Couldn't reach Messages: %s" % exc
        if proc.returncode != 0:
            return ("Couldn't send via Messages: %s" %
                    (proc.stderr or "").strip())
        return "Messaged %s: \"%s\"." % (handle, message)

    if service == "whatsapp":
        digits = re.sub(r"[^0-9+]", "", to)
        if not _PHONE_RE.match(to):
            matches = _resolve_contacts(to)
            withph = [m for m in matches if m["phones"]]
            if not withph:
                return ("WhatsApp needs a phone number and I couldn't find "
                        "one for '%s' in Contacts. Give me the number "
                        "(with country code)." % to)
            if len(withph) > 1:
                listing = "; ".join("%s (%s)" % (m["name"], m["phones"][0])
                                    for m in withph[:6])
                return ("Several contacts match '%s': %s. Which one?"
                        % (to, listing))
            digits = re.sub(r"[^0-9+]", "", withph[0]["phones"][0])
        if _dry_run():
            return ("[dry-run] would open WhatsApp to %s pre-filled with "
                    "\"%s\"." % (digits, message))
        url = "whatsapp://send?phone=%s&text=%s" % (
            digits.lstrip("+"), quote(message))
        proc = _run(["open", url])
        if proc.returncode == 0:
            return ("Opened WhatsApp with a message to %s pre-filled — press "
                    "Enter to send." % digits)
        return ("Couldn't open WhatsApp (%s). Is the app installed?"
                % (proc.stderr or "").strip())

    if service == "telegram":
        url = "https://t.me/share/url?url=&text=%s" % quote(message)
        _run(["open", url])
        return ("Opened Telegram's share sheet with the message — pick %s "
                "and send. (Telegram has no scriptable direct-send.)" % to)

    _WEB = {
        "instagram": "https://www.instagram.com/%s/",
        "twitter": "https://twitter.com/%s",
        "x": "https://x.com/%s",
        "messenger": "https://www.messenger.com/t/%s",
        "facebook": "https://www.facebook.com/%s",
    }
    handle = to.lstrip("@").strip()
    if service in _WEB:
        if _dry_run():
            return ("[dry-run] would open %s's %s profile to confirm the "
                    "account, then you'd send \"%s\"."
                    % (handle, service, message))
        url = _WEB[service] % quote(handle)
        _run(["open", url])
        return ("Opened %s's %s profile in the browser. These sites have no "
                "safe scripted DM, so I can't auto-send — check it's the "
                "right account, then send \"%s\" yourself. If it's the wrong "
                "person or the handle doesn't exist, tell me and I'll search "
                "again." % (handle, service, message))

    # unknown service → a quick web SEARCH (no page reads, so ~2-3s not ~22s)
    # to surface candidate accounts for the user to confirm
    if _dry_run():
        return ("[dry-run] would web-search '%s %s' to find the account, then "
                "you'd confirm and send \"%s\"." % (service, handle, message))
    if not device.is_online():
        return ("I don't have a built-in integration for '%s' and I'm offline, "
                "so I can't look it up. Give me a link or use a service I "
                "support (imessage, whatsapp, telegram, instagram, …)." % service)
    pairs = _search_urls("%s %s profile" % (service, handle))
    if not pairs:
        return ("I don't have a built-in integration for '%s' and couldn't "
                "find '%s' online. Give me a link or try another service."
                % (service, handle))
    lines = "\n".join("• %s — %s" % (t, u) for t, u in pairs[:5])
    return ("I don't have a direct integration for '%s'. Top matches for "
            "'%s' — tell me which is the right account and I'll open it so "
            "you can send \"%s\":\n%s" % (service, handle, message, lines))


def _tool_current_time(args: Dict[str, Any]) -> str:
    now = time.localtime()
    return time.strftime(
        "It is %I:%M:%S %p on %A, %B %d, %Y (%Z).", now).replace(" 0", " ")


def _tool_device_info(args: Dict[str, Any]) -> str:
    return device.full_report()


def _tool_calculate(args: Dict[str, Any]) -> str:
    return mathkit.evaluate(_as_str(args.get("expression")))


def _tool_tell_joke(args: Dict[str, Any]) -> str:
    return jokes.random_joke(_as_str(args.get("category")) or None)


def _make_system_stats(stats_mod: Any) -> Callable[[Dict[str, Any]], str]:
    def _tool_system_stats(args: Dict[str, Any]) -> str:
        try:
            snap = stats_mod.snapshot()
        except Exception as exc:
            return "Couldn't read system stats: %s" % exc
        if not isinstance(snap, dict):
            return "System stats unavailable."
        if isinstance(snap.get("net"), dict):  # flatten nested net rates
            snap = dict(snap, **snap["net"])

        def pick(*keys: str) -> float:
            for k in keys:
                v = _num(snap.get(k))
                if v is not None:
                    return v
            return 0.0

        cpu = pick("cpu", "cpu_percent", "cpu_pct")
        gpu = pick("gpu", "gpu_percent", "gpu_pct")
        mem = pick("mem", "memory", "mem_percent", "mem_pct", "ram")
        down = pick("net_down", "net_down_kbps", "down", "down_kbps",
                    "rx_kbps", "net_rx")
        up = pick("net_up", "net_up_kbps", "up", "up_kbps", "tx_kbps",
                  "net_tx")
        return ("CPU %.0f%% · GPU %.0f%% · MEM %.0f%% · "
                "NET ↓%.1f KB/s ↑%.1f KB/s" % (cpu, gpu, mem, down, up))
    return _tool_system_stats


def _make_get_stock(trade_mod: Any) -> Callable[[Dict[str, Any]], str]:
    def _tool_get_stock(args: Dict[str, Any]) -> str:
        symbol = _as_str(args.get("symbol")).upper()
        if not symbol:
            return "Give me a ticker symbol, e.g. AAPL."
        if not device.is_online():
            return ("The machine is offline — stock quotes require internet. "
                    "I can still help you with everything on-device.")
        try:
            q = trade_mod.quote(symbol)
        except Exception as exc:
            return "Couldn't get a quote for %s: %s" % (symbol, exc)
        if isinstance(q, str):
            return q  # pass error strings straight through
        if not isinstance(q, dict):
            return "No quote available for %s." % symbol
        if q.get("error"):
            return str(q["error"])
        price = _num(q.get("price"))
        change = _num(q.get("change"))
        pct = _num(q.get("change_pct", q.get("change_percent")))
        if price is None:
            return "No price available for %s." % symbol
        line = "{}: ${:,.2f}".format(q.get("symbol") or symbol, price)
        if change is not None and pct is not None:
            arrow = "▲" if change >= 0 else "▼"
            line += "  %s %+.2f (%+.2f%%)" % (arrow, change, pct)
        return line
    return _tool_get_stock


def _make_get_news(news_mod: Any) -> Callable[[Dict[str, Any]], str]:
    def _tool_get_news(args: Dict[str, Any]) -> str:
        source = _as_str(args.get("source")).lower() or None
        if not device.is_online():
            return ("The machine is offline — news requires internet. "
                    "I can still help you with everything on-device.")
        try:
            raw = news_mod.fetch(source=source, limit=5)
        except Exception as exc:
            return "Couldn't fetch news: %s" % exc
        items = raw
        if isinstance(raw, dict):
            if raw.get("error"):
                return str(raw["error"])
            items = (raw.get("items") or raw.get("articles")
                     or raw.get("entries") or [])
        if not isinstance(items, list) or not items:
            return "No headlines available right now."
        lines = []
        for it in items[:5]:
            if not isinstance(it, dict):
                continue
            title = html.unescape(_as_str(it.get("title")))
            if not title:
                continue
            label = (_as_str(it.get("source_label")) or _as_str(it.get("source"))
                     or (source or "news"))
            lines.append("• %s — %s" % (title, label))
        return "\n".join(lines) if lines else "No headlines available right now."
    return _tool_get_news


class Registry:
    """Holds every tool: schema (for the LLM) + gate + implementation."""

    def __init__(self) -> None:
        self._tools: Dict[str, Dict[str, Any]] = {}

    def register(self, name: str, description: str,
                 properties: Dict[str, Any], required: List[str],
                 func: Callable[[Dict[str, Any]], str],
                 gate: Optional[str] = None) -> None:
        self._tools[name] = {
            "gate": gate,
            "func": func,
            "model": _build_arg_model(name, properties, required),
            "schema": {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": {
                        "type": "object",
                        "properties": properties,
                        "required": required,
                    },
                },
            },
        }

    def schemas(self, config: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        caps = ((config or {}).get("capabilities") or {})
        out: List[Dict[str, Any]] = []
        for tool in self._tools.values():
            gate = tool["gate"]
            if gate is None or caps.get(gate):
                out.append(tool["schema"])
        return out

    def parameters_for(self, name: str) -> Optional[Dict[str, Any]]:
        """The JSON-schema `parameters` block for a tool, or None."""
        tool = self._tools.get(name)
        if tool is None:
            return None
        return tool["schema"]["function"].get("parameters")

    def repair(self, name: Any, args: Any) -> Tuple[str, Any, List[str]]:
        """Fix a near-miss call (play_youtube_video→play_youtube, openApp→
        open_app, {"q":…}→{"query":…}) so an understood request doesn't cost a
        whole extra model round-trip to correct.

        MUST be called before the confirmation gate — the gate has to see the
        name that will really run. Returns (name, args, notes); notes is empty
        when nothing changed. Never raises: on any failure the call is passed
        through untouched and the normal corrective error path takes over."""
        try:
            return toolfix.repair_call(
                _as_str(name), args, list(self._tools), self.parameters_for)
        except Exception:
            return _as_str(name), args, []

    def execute(self, name: str, args: Any,
                config: Optional[Dict[str, Any]]) -> str:
        try:
            name = _as_str(name)
            tool = self._tools.get(name)
            if tool is None:
                return "Unknown tool: %s" % (name or "(unnamed)")

            gate = tool["gate"]
            caps = ((config or {}).get("capabilities") or {})
            if gate is not None and not caps.get(gate):
                return "That capability is disabled in settings."

            coerced = self._coerce_args(name, args)
            missing = self._missing_required(name, coerced)
            if missing:
                # a precise, correctable error the model can fix — catches
                # absent OR blank required args (Pydantic below owns types)
                return ("Missing required argument(s) for %s: %s. Call %s "
                        "again with %s filled in." %
                        (name, ", ".join(missing), name, ", ".join(missing)))
            ok, cleaned = self._validate(name, coerced)
            if not ok:
                return cleaned   # a friendly, correctable validation message
            result = tool["func"](cleaned)
            if not isinstance(result, str):
                result = str(result)
            return result if result.strip() else "Done."
        except Exception as exc:
            return "Tool %s failed: %s" % (name, exc)

    def _validate(self, name: str, args: Dict[str, Any]):
        """Pydantic-validate the coerced args. Returns (True, clean_dict) or
        (False, correctable_message). Falls back to pass-through if the tool
        has no model (never blocks a call over a validation-layer hiccup)."""
        model = self._tools[name].get("model")
        if model is None:
            return (True, args)
        try:
            obj = model(**args)
        except ValidationError as exc:
            parts = []
            for err in exc.errors():
                loc = ".".join(str(p) for p in err.get("loc", ())) or "?"
                parts.append("%s (%s)" % (loc, err.get("msg", "invalid")))
            return (False, "Invalid arguments for %s: %s. Call %s again with "
                    "corrected values." % (name, "; ".join(parts[:4]), name))
        except Exception:
            return (True, args)   # unexpected → don't block, tool coerces
        # keep validated/coerced values, but preserve any extra keys the
        # tool func may read that Pydantic dropped (extra='ignore')
        clean = dict(args)
        clean.update(obj.model_dump(exclude_none=True))
        return (True, clean)

    def _missing_required(self, name: str, args: Dict[str, Any]) -> List[str]:
        """Required schema fields that are absent or blank after coercion."""
        required = (self._tools[name]["schema"]["function"]
                    ["parameters"].get("required") or [])
        missing = []
        for field in required:
            val = args.get(field)
            if val is None or (isinstance(val, str) and not val.strip()):
                missing.append(field)
        return missing

    def _coerce_args(self, name: str, args: Any) -> Dict[str, Any]:
        """Models hand back messy arguments; make a best-effort dict."""
        if isinstance(args, dict):
            # unwrap {"raw": "..."} produced by llm.py when JSON parse failed
            if set(args.keys()) == {"raw"} and isinstance(args["raw"], str):
                return self._coerce_args(name, args["raw"])
            return args
        if isinstance(args, str):
            text = args.strip()
            if text.startswith("{"):
                try:
                    parsed = json.loads(text)
                    if isinstance(parsed, dict):
                        return parsed
                except ValueError:
                    pass
            # a bare string: map it onto the tool's single required param
            required = (self._tools[name]["schema"]["function"]
                        ["parameters"].get("required") or [])
            if len(required) == 1:
                return {required[0]: text}
            props = list(self._tools[name]["schema"]["function"]
                         ["parameters"].get("properties") or [])
            if len(props) == 1:
                return {props[0]: text}
            return {}
        return {}


def build_default_registry(trade: Any, news: Any, stats: Any, history: Any = None,
                           config: Optional[Dict[str, Any]] = None, llm: Optional[Any] = None) -> Registry:
    """Create the full tool set. trade/news/stats are injected modules
    (core.trade, core.news, core.stats) to avoid import cycles."""
    r = Registry()
    cfg = config or {}

    r.register(
        "open_app",
        "Open a Mac application by name. Use for 'open/launch/start <app>'.",
        {"name": {"type": "string",
                  "description": "App name, e.g. 'Safari'"}},
        ["name"], _tool_open_app, gate="computer_control")

    r.register(
        "quit_app",
        "Quit a running Mac application by name.",
        {"name": {"type": "string",
                  "description": "App name, e.g. 'Spotify'"}},
        ["name"], _tool_quit_app, gate="computer_control")

    r.register(
        "set_volume",
        "Set the Mac's speaker volume, or mute/unmute it.",
        {"level": {"type": "integer",
                   "description": "Volume 0-100, e.g. 40"},
         "mute": {"type": "boolean",
                  "description": "true to mute, e.g. true"}},
        [], _tool_set_volume, gate="computer_control")

    r.register(
        "media_control",
        "Control music playback (Spotify or Apple Music).",
        {"action": {"type": "string",
                    "enum": ["play", "pause", "next", "previous"],
                    "description": "One of play/pause/next/previous, e.g. 'pause'"}},
        ["action"], _tool_media_control, gate="computer_control")

    r.register(
        "apple_music_control",
        "Control Apple Music or macOS Music.app. Supported actions: "
        "'play' (resume or play queried track/album/artist), 'pause', 'toggle', 'stop', "
        "'next', 'previous', 'seek' (jump to seconds or MM:SS timestamp, e.g. value='1:15' or '30'), "
        "'play_lyric' (jump to exact timestamp of a selected lyric phrase in the song, e.g. value='i am a mess'), "
        "'volume' (set sound volume 0-100, e.g. value='80'), 'shuffle' (toggle or set on/off), "
        "'repeat' (off, one, all), 'status' (get detailed track, position, volume, and playback state), "
        "'lyrics' (fetch synced or plain lyrics), 'browse' / 'search' (search Apple Music catalog & library), "
        "'favorite' / 'love', 'dislike', 'list_playlists', 'list_library'.",
        {
            "action": {
                "type": "string",
                "description": "The action: play, pause, toggle, stop, next, previous, seek, play_lyric, volume, shuffle, repeat, status, lyrics, browse, favorite, dislike, list_playlists, list_library."
            },
            "value": {
                "type": "string",
                "description": "Optional value for the action (e.g. lyric phrase 'i am a mess', timestamp '0:30', volume '80', repeat 'one', query string)."
            },
            "query": {
                "type": "string",
                "description": "Optional track, artist, album, or playlist search query."
            }
        },
        ["action"],
        _tool_apple_music_control,
        gate="computer_control")

    r.register(
        "take_screenshot",
        "Take a screenshot of the whole screen and save it to the Desktop.",
        {}, [], _tool_take_screenshot, gate="computer_control")

    r.register(
        "open_path",
        "Open a file or folder on this Mac in its default app.",
        {"path": {"type": "string",
                  "description": "File or folder path, e.g. '~/Downloads'"}},
        ["path"], _tool_open_path, gate="computer_control")

    r.register(
        "write_file",
        "Write code or text to a real file in Yasumi's workspace folder. "
        "Use this WHENEVER the user asks you to 'make a file', 'save this "
        "as a file', build an HTML page/game/app, or otherwise create "
        "something runnable — you write the COMPLETE file content yourself "
        "(no placeholders), then confirm. Pair with open_in_chrome to run "
        "HTML. This is a real action: never just say you created a file — "
        "call this tool.",
        {"filename": {"type": "string",
                      "description": "File name with extension, e.g. "
                                     "'game.html' or 'script.py'"},
         "content": {"type": "string",
                     "description": "The full file content, verbatim"}},
        ["filename", "content"], _tool_write_file, gate="computer_control")

    r.register(
        "open_in_chrome",
        "Open a file (usually one you just wrote with write_file) in Google "
        "Chrome, falling back to the default browser. Use to actually RUN an "
        "HTML file so the user can see/play it.",
        {"filepath": {"type": "string",
                      "description": "A workspace filename like 'game.html', "
                                     "or a full path"}},
        ["filepath"], _tool_open_in_chrome, gate="computer_control")

    r.register(
        "list_folder",
        "List the files inside a folder on this Mac.",
        {"path": {"type": "string",
                  "description": "Folder path, e.g. '~/Desktop'"}},
        ["path"], _tool_list_folder, gate="computer_control")

    r.register(
        "search_files",
        "Search for files or media anywhere on this Mac by name or content using Spotlight.",
        {"query": {"type": "string",
                   "description": "Search query for file names or contents (e.g. 'holiday photos', 'budget.xls')"}},
        ["query"], _tool_search_files, gate="computer_control")

    r.register(
        "read_file",
        "Read the text content of a local file — txt, md, csv, docx, rtf, "
        "html, pdf and more. Use when the user gives you a document to "
        "read, summarize, learn from, or answer questions about. Works "
        "fully offline.",
        {"path": {"type": "string",
                  "description": "File path, e.g. '~/Documents/notes.docx'"}},
        ["path"], _tool_read_file, gate="computer_control")

    r.register(
        "speak",
        "Say a short text out loud through the Mac's speakers.",
        {"text": {"type": "string",
                  "description": "What to say, e.g. 'Hello'"}},
        ["text"], _tool_speak, gate="computer_control")

    r.register(
        "sleep_display",
        "Turn off (sleep) the Mac's display immediately.",
        {}, [], _tool_sleep_display, gate="computer_control")

    r.register(
        "create_document",
        "Write a real document file (Word .docx by default) into ~/Documents "
        "and open it. Use when the user asks to make/write a document, "
        "letter, essay, report or note file. YOU write the full content.",
        {"title": {"type": "string",
                   "description": "Document title, e.g. 'Trip Plan'"},
         "content": {"type": "string",
                     "description": "The full document text. Markdown-style "
                                    "allowed: '# Heading', '- bullet', "
                                    "'**bold**'."},
         "format": {"type": "string", "enum": ["docx", "rtf", "txt"],
                    "description": "File type, default 'docx'"},
         "open_after": {"type": "boolean",
                        "description": "Open it when done, default true"}},
        ["title", "content"], _tool_create_document, gate="computer_control")

    r.register(
        "run_applescript",
        "Run AppleScript to automate ANY named Mac app for complex, "
        "multi-step tasks beyond the other tools — Pages, Numbers, "
        "Keynote, Mail, Calendar, Reminders, Notes, Finder, Safari, "
        "Music, or any app with a scripting dictionary. For apps with no "
        "AppleScript support, drive their UI via 'tell application "
        "\"System Events\" to ...' (click buttons, type, press keys) — "
        "needs Accessibility permission. Write complete, valid "
        "AppleScript; chain multiple tell blocks for multi-step tasks.",
        {"script": {"type": "string",
                    "description": "Full AppleScript source to execute"}},
        ["script"], _tool_run_applescript, gate="computer_control")

    r.register(
        "set_system_setting",
        "Change a macOS system setting directly: dark_mode (on/off/"
        "toggle), wifi (on/off), bluetooth (on/off), airdrop (turns on "
        "Wi-Fi + Bluetooth and opens AirDrop for sharing), mute/unmute, "
        "brightness (up/down), or open a specific System Settings pane "
        "(open_pane with value like 'displays', 'privacy'). Use this "
        "instead of run_applescript for these. For 'airdrop'/'share to "
        "people nearby' use setting='airdrop'.",
        {"setting": {"type": "string",
                     "description": "One of: dark_mode, wifi, bluetooth, "
                                    "airdrop, mute, unmute, brightness, "
                                    "do_not_disturb, night_shift, open_pane"},
         "value": {"type": "string",
                   "description": "on/off/toggle, up/down, or a pane "
                                  "name for open_pane"},
         "steps": {"type": "integer",
                   "description": "For brightness: how many key presses "
                                  "(1-16, default 4)"}},
        ["setting"], _tool_set_system_setting, gate="computer_control")

    r.register(
        "compose_email",
        "Write an email to someone. Opens a compose window (Mail app, or "
        "Gmail in the browser with service='gmail') with the recipient, "
        "subject and message already filled in so the user can review and "
        "hit Send. A recipient name is looked up in Contacts; if several "
        "match, you'll be told to pick one. Set send=true ONLY when the "
        "user clearly wants it sent without review — that pauses for an "
        "explicit Allow.",
        {"to": {"type": "string",
                "description": "Email address or a contact name"},
         "subject": {"type": "string", "description": "The subject line"},
         "body": {"type": "string",
                  "description": "The full message you compose"},
         "service": {"type": "string",
                     "description": "'mail' (default) or 'gmail'"},
         "send": {"type": "boolean",
                  "description": "true = actually send (asks the user to "
                                 "confirm first); default false = leave a "
                                 "ready-to-send draft"}},
        ["to", "body"], _tool_compose_email, gate="computer_control")

    r.register(
        "instagram_dm",
        "Send an Instagram DM. Give the raw request in 'request' (e.g. 'dm "
        "the guy whose username has 200820 saying hey' or 'message "
        "@john_doe_99 hi'). Yasumi opens Instagram web, reads your DM/thread "
        "list, figures out WHICH username you mean by analyzing the handle, "
        "names, digits and special characters in your words, opens that "
        "chat, TYPES the message and SENDS it automatically. It never "
        "guesses the person: if the match is at all uncertain it stops and "
        "lists the candidates for you to pick instead of sending, and every "
        "send is verified afterwards. Pass send=false to type without "
        "sending. Needs Chrome, you logged into "
        "Instagram, and (once) Chrome ▸ View ▸ Developer ▸ 'Allow "
        "JavaScript from Apple Events'.",
        {"request": {"type": "string",
                     "description": "The full natural-language DM request, "
                                    "including who to text and what to say"}},
        ["request"], lambda args: _tool_instagram_dm(args, llm=llm), gate="computer_control")

    r.register(
        "send_message",
        "Message someone on a chat service. service is 'imessage' (default), "
        "'whatsapp', 'telegram', 'instagram', 'messenger', 'twitter'/'x', or "
        "another name. A contact name is resolved via Contacts (you'll be "
        "asked to choose if several match, and told if none are found — "
        "never guess the recipient). iMessage sends after an explicit Allow "
        "(send=true); WhatsApp/Telegram open pre-filled for the user to hit "
        "Enter; web services (Instagram etc.) open the profile to confirm "
        "the right account since they can't be safely auto-sent.",
        {"service": {"type": "string",
                     "description": "imessage, whatsapp, telegram, instagram, "
                                    "messenger, twitter/x, …"},
         "to": {"type": "string",
                "description": "Contact name, phone number, email, or handle"},
         "message": {"type": "string", "description": "The text to send"},
         "send": {"type": "boolean",
                  "description": "iMessage only: true actually sends (asks "
                                 "the user to confirm first)"}},
        ["to", "message"], _tool_send_message, gate="computer_control")

    for spec in player.tool_specs():
        r.register(spec["name"], spec["description"], spec["properties"],
                   spec["required"], spec["func"], gate="computer_control")

    r.register(
        "web_search",
        "Search the web via Google (DuckDuckGo fallback). Returns the top "
        "5 results with titles, URLs and snippets. Use for fresh or "
        "factual information; needs internet.",
        {"query": {"type": "string",
                   "description": "Search terms, e.g. 'macOS 27 release date'"}},
        ["query"], _tool_web_search, gate="web_access")

    r.register(
        "read_webpage",
        "Fetch a web page and return its readable text. Use after web_search "
        "to read a promising result.",
        {"url": {"type": "string",
                 "description": "Page URL, e.g. 'https://example.com/article'"}},
        ["url"], _tool_read_webpage, gate="web_access")

    r.register(
        "index_documents",
        "Index local folders/files so Yasumi can answer from YOUR documents "
        "with no language model — fully offline and private. Use when the "
        "user says 'index my notes/docs/folder'.",
        {"paths": {"type": "string",
                   "description": "Folder(s) or file(s), comma separated"}},
        ["paths"], _tool_index_documents, gate="computer_control")

    r.register(
        "search_documents",
        "Search the user's indexed documents and return verbatim passages "
        "with their source file. Use for questions about the user's own "
        "notes, papers or code.",
        {"query": {"type": "string", "description": "What to look for"}},
        ["query"], _tool_search_documents, gate="computer_control")

    r.register(
        "play_received_video",
        "Open a conversation and PLAY the most recent video the other person "
        "sent, on Instagram or WhatsApp. Use for 'play the video X sent me'. "
        "Confirms it is really playing before saying so.",
        {"person": {"type": "string",
                    "description": "Who sent it, e.g. 'anajuliaconejo_'"},
         "service": {"type": "string",
                     "description": "instagram (default) or whatsapp"}},
        [], _tool_play_received_video, gate="computer_control")

    r.register(
        "solve_problem",
        "Work a multi-step numeric problem out EXACTLY. Yasumi plans the "
        "steps, then every number is computed by the maths engine, never by "
        "the model — so arithmetic slips are impossible. Use for word "
        "problems, multi-stage percentages, unit conversions, finance or "
        "physics questions with more than one calculation. It shows each "
        "step and reports any step it cannot compute instead of guessing.",
        {"problem": {"type": "string",
                     "description": "The full problem in the user's words"}},
        ["problem"],
        lambda a: _tool_solve_problem(a, llm), gate=None)

    r.register(
        "play_roblox",
        "Open a specific game (experience) in Roblox by name. Searches "
        "Roblox's catalogue, matches on the name and breaks ties using the "
        "LIVE player count, then launches it. If two games match closely it "
        "asks which one instead of guessing. Use for 'play 99 nights in the "
        "forest on roblox'.",
        {"game": {"type": "string",
                  "description": "Game name, e.g. '99 Nights in the Forest'"}},
        ["game"], _tool_play_roblox, gate="computer_control")

    r.register(
        "play_geometry_dash",
        "Open Geometry Dash, optionally trying to reach a main-campaign "
        "level by name or number ('Stereo Madness', 'level 14'). NOTE: the "
        "game has no readable state, so menu navigation is sent blind and "
        "reported as attempted-not-confirmed, with a screenshot to check.",
        {"level": {"type": "string",
                   "description": "Level name or number (optional)"}},
        [], _tool_play_geometry_dash, gate="computer_control")

    r.register(
        "control_playback",
        "Control a video already open in Chrome: play, pause, stop, or SEEK "
        "to a timestamp ('11:29'). Use for 'skip to 11:29', 'pause the "
        "video', 'resume it'. Works on YouTube, Instagram and any HTML5 "
        "player; verifies the player actually moved before confirming.",
        {"action": {"type": "string",
                    "description": "play | pause | stop | seek"},
         "at": {"type": "string",
                "description": "Timestamp like 11:29 or 1:02:03"},
         "site": {"type": "string",
                  "description": "youtube.com (default) or instagram.com"}},
        [], _tool_control_playback, gate="computer_control")

    r.register(
        "can_i_control",
        "Check whether Yasumi can act INSIDE a given app or game (e.g. "
        "roblox, geometry dash, youtube) before promising to. Use this "
        "instead of guessing when the user asks for in-app actions.",
        {"target": {"type": "string", "description": "App or game name"}},
        ["target"], _tool_can_i_control, gate=None)

    r.register(
        "market_sentiment",
        "Analyse market TRENDS and SENTIMENT for a ticker or topic from live "
        "news (Google News + Yahoo Finance) and trader social posts "
        "(StockTwits bullish/bearish tags). Use for 'what's the sentiment on "
        "NVDA', 'how is the market feeling', 'any news moving TSLA'. "
        "Complements get_stock, which covers price/technicals only.",
        {"symbol": {"type": "string", "description": "Ticker, e.g. NVDA"},
         "topic": {"type": "string",
                   "description": "Or a topic, e.g. 'AI chip stocks'"}},
        [], _tool_market_sentiment, gate="web_access")

    r.register(
        "read_messages",
        "READ incoming messages: the latest message in each conversation on "
        "Instagram, WhatsApp, Discord or Messenger (from the logged-in Chrome "
        "tab), or recent iMessages. Set thread=true to read the currently "
        "OPEN conversation instead of the list. Use whenever the user asks "
        "what someone said, who messaged, or to check their DMs.",
        {"service": {"type": "string",
                     "description": "instagram | whatsapp | discord | "
                                    "messenger | imessage"},
         "limit": {"type": "integer", "description": "How many (default 8)"},
         "thread": {"type": "boolean",
                    "description": "true = read the open conversation"}},
        [], _tool_read_messages, gate="computer_control")

    r.register(
        "read_notifications",
        "Read recent macOS Notification Centre entries (app, title, body, "
        "time). Use when the user asks what notifications they have or what "
        "they missed.",
        {"limit": {"type": "integer", "description": "How many (default 12)"}},
        [], _tool_read_notifications, gate="computer_control")

    r.register(
        "answer_online",
        "Look something up on the web and get the answer in ONE step: it "
        "searches and reads the top results in the background (no browser "
        "window opens) and hands you the real page text. Use this for ANY "
        "question about current events, facts, prices, people, or anything "
        "you're not certain of — then answer strictly from the returned "
        "text and cite the source. Prefer this over web_search+read_webpage "
        "for a straight factual question.",
        {"query": {"type": "string",
                   "description": "What to find out, e.g. 'current world "
                                  "population' or 'who won the 2026 F1 opener'"}},
        ["query"], _tool_answer_online, gate="web_access")

    r.register(
        "open_url",
        "Open a URL in the user's default browser. Use when the user wants "
        "to SEE a site, not when you need to read it yourself.",
        {"url": {"type": "string",
                 "description": "URL, e.g. 'https://github.com'"}},
        ["url"], _tool_open_url, gate="web_access")

    r.register(
        "play_youtube",
        "Search for a video on YouTube and start playing it automatically. "
        "Use this when the user asks to play something on YouTube, like 'play mr beast'.",
        {"query": {"type": "string",
                   "description": "What to search for and play, e.g. 'mr beast' or 'lofi hip hop'"}},
        ["query"], _tool_play_youtube, gate="web_access")

    r.register(
        "run_python",
        "Run a temporary Python 3 script on this Mac and return its output. "
        "Use this for deeply system-rooted tasks, complex file parsing, API "
        "requests, and data transformations. You have access to the standard "
        "library (os, sys, json, re, subprocess, tempfile, sqlite3). ALWAYS "
        "use this instead of run_shell for complex logic or text processing.",
        {"script": {"type": "string",
                    "description": "Full Python script to run, e.g. 'import os; print(os.cpu_count())'"}},
        ["script"], _tool_run_python, gate="shell_commands")

    r.register(
        "read_system_logs",
        "Fetch recent macOS system logs to troubleshoot crashes or system events. "
        "Works by running 'log show'. Use cautiously as logs can be noisy.",
        {"minutes": {"type": "integer",
                     "description": "How many minutes back to look, default 10"},
         "query": {"type": "string",
                   "description": "Optional text to search for in eventMessage"}},
        [], _tool_read_system_logs, gate="shell_commands")

    r.register(
        "run_shell",
        "Run a shell command on this Mac and return its output. Powerful — "
        "use only when no other tool fits.",
        {"command": {"type": "string",
                     "description": "Command, e.g. 'ls ~/Desktop'"}},
        ["command"], _tool_run_shell, gate="shell_commands")

    r.register(
        "run_cpp",
        "Autonomously write, compile, and execute C++ code on this Mac using clang++ with max -O3 optimization. "
        "Use this for extremely high-performance or mathematically complex tasks where Python/Shell would be too slow.",
        {"code": {"type": "string",
                  "description": "The complete C++ source code to compile and execute."}},
        ["code"], _tool_run_cpp, gate="shell_commands")

    r.register(
        "run_powershell",
        "Run a PowerShell (pwsh) script on this Mac and return its output. "
        "Use when the user asks for PowerShell specifically or wants "
        "PowerShell cmdlets / .NET; for ordinary macOS shell use run_shell.",
        {"script": {"type": "string",
                    "description": "PowerShell to run, e.g. "
                                   "'Get-Date; (2+2)'"}},
        ["script"], _tool_run_powershell, gate="shell_commands")

    r.register(
        "cyber_analyst",
        "Engage the Cyber-Level Analyst for processing images, reviewing massive codebases, or analyzing large documents.",
        {"target_path": {"type": "string",
                         "description": "Absolute path to the image, document, or codebase directory."},
         "query": {"type": "string",
                   "description": "What the analyst should look for or review."}},
        ["target_path", "query"],
        lambda args: _tool_cyber_analyst_dispatch(args, cfg),
        gate="shell_commands")

    r.register(
        "autonomous_agent",
        "Fully automate a multi-step task on this Mac. A plan→act loop runs "
        "each step on the best engine — PowerShell 7 (pwsh) for files/data/"
        "system work, AppleScript for controlling apps (Notes, Mail, Finder, "
        "Safari, Music, System Events), bash, or python3 — reading each "
        "result before the next step. Use for genuinely multi-step goals "
        "('organize my Downloads by type and report sizes', 'create a note "
        "then email its contents'). Runs live after one Allow at launch; a "
        "destructive-command blocklist screens every step. Pass dry_run=true "
        "to rehearse the plan without executing.",
        {"goal": {"type": "string",
                  "description": "The multi-step task to fully automate."},
         "dry_run": {"type": "boolean",
                     "description": "true = rehearse only (plan, run nothing). "
                                    "Omit for live execution."}},
        ["goal"],
        lambda args: _tool_autonomous_agent_dispatch(args, cfg, llm),
        gate="shell_commands")

    r.register(
        "app_search",
        "Run a search or navigation INSIDE an app on request: Instagram "
        "(open a profile or drive its search), WhatsApp (search chats), or "
        "email (Gmail/Mail search). Use when the user says things like "
        "'search X on instagram', 'find messages from Y on whatsapp', or "
        "'search my email for Z'. Navigation only — never sends anything.",
        {"app": {"type": "string",
                 "description": "instagram, whatsapp, or email (gmail/mail)."},
         "query": {"type": "string",
                   "description": "What to search for, or a handle/name to "
                                  "open."}},
        ["app", "query"], _tool_app_search, gate="computer_control")

    r.register(
        "current_time",
        "Get the current local date, time and timezone.",
        {}, [], _tool_current_time, gate=None)

    r.register(
        "system_stats",
        "Get this Mac's live CPU, GPU, memory and network usage.",
        {}, [], _make_system_stats(stats), gate=None)

    r.register(
        "device_info",
        "Get this Mac's full specifications: model, chip, cores, RAM, "
        "macOS version, disk space, battery, uptime, local IP and "
        "network status. Works fully offline.",
        {}, [], _tool_device_info, gate=None)

    r.register(
        "calculate",
        "Do exact math on-device (no internet, no guessing): arithmetic, "
        "percentages ('15% of 240'), powers, roots, trig, logs, "
        "factorials, gcd/lcm, comb/perm — PLUS symbolic math: 'solve "
        "x^2 - 5x + 6 = 0', 'differentiate sin(x)*x^2', 'integrate 1/x "
        "from 1 to e', 'limit sin(x)/x as x -> 0', 'simplify/factor/"
        "expand <expr>'. ALWAYS use this for any calculation, equation "
        "or algebra instead of working it out yourself. Trig is in "
        "radians (sind/cosd/tand for degrees); log is base 10, ln is "
        "natural.",
        {"expression": {"type": "string",
                        "description": "The expression or command, e.g. "
                                       "'(2300*1.18)/12' or "
                                       "'solve 3x + 7 = 22'"}},
        ["expression"], _tool_calculate, gate=None)

    r.register(
        "tell_joke",
        "Tell a joke from Yasumi's offline joke bank — instant, no "
        "internet or reasoning needed. Use whenever the user asks for a "
        "joke, a laugh, or something funny.",
        {"category": {"type": "string", "enum": jokes.categories(),
                      "description": "Optional style, e.g. 'tech' or 'dad'"}},
        [], _tool_tell_joke, gate=None)

    r.register(
        "get_stock",
        "Get the live price and daily change for a stock ticker.",
        {"symbol": {"type": "string",
                    "description": "Ticker symbol, e.g. 'AAPL'"}},
        ["symbol"], _make_get_stock(trade), gate=None)

    r.register(
        "get_news",
        "Get the latest 5 news headlines, optionally from one source.",
        {"source": {"type": "string",
                    "enum": ["forbes", "ign", "verge", "apple", "nyt"],
                    "description": "Optional source, e.g. 'verge'"}},
        [], _make_get_news(news), gate=None)

    def _make_search_chat_history(hist: Any):
        def _tool_search_chat_history(args: Dict[str, Any]) -> str:
            if not hist:
                return "Chat history store is not available."
            query = args.get("query", "").lower()
            if not query:
                return "Please provide a query."
            
            results = []
            import datetime
            sessions = hist.list_sessions()
            for s in sessions:
                full = hist.get(s["id"])
                if not full:
                    continue
                for msg in full.get("messages", []):
                    content = str(msg.get("content", ""))
                    if query in content.lower():
                        role = msg.get("role", "unknown")
                        dt = datetime.datetime.fromtimestamp(msg.get("ts", s.get("created", 0)))
                        date_str = dt.strftime("%Y-%m-%d %H:%M")
                        snip = content.strip().replace("\\n", " ")[:200]
                        results.append(f"[{date_str}] {role}: {snip}...")
                        if len(results) >= 15:
                            break
                if len(results) >= 15:
                    break
            
            if not results:
                return f"No past messages found matching '{query}'."
            return "Found the following messages in history:\\n" + "\\n".join(results)
        return _tool_search_chat_history

    r.register(
        "search_chat_history",
        "Search your past chat history with the user across all past sessions. "
        "Use this whenever the user asks about something they said before, "
        "or past interactions (e.g., 'when was the first time I said hello').",
        {"query": {"type": "string",
                   "description": "The exact word or phrase to search for, e.g., 'hello'"}},
        ["query"], _make_search_chat_history(history), gate=None)

    def _tool_get_current_song(args: Dict[str, Any]) -> str:
        return player.get_current_song()

    r.register(
        "get_current_song",
        "Check what song or music track is currently playing on Spotify or Apple Music on this Mac.",
        {},
        [], _tool_get_current_song, gate="media")

    r.register(
        "weather",
        "Get the current local weather using wttr.in.",
        {}, [], _tool_weather, gate=None)


    return r

def _tool_search_files(args: Dict[str, Any]) -> str:
    query = _as_str(args.get("query"))
    if not query:
        return "Give me a query to search for."
    try:
        proc = _run(["mdfind", query], timeout=15)
        if proc.returncode == 0:
            lines = (proc.stdout or "").strip().split("\n")
            if not lines or not lines[0]:
                return f"No files found matching '{query}'"
            if len(lines) > 20:
                return f"Found {len(lines)} files matching '{query}'. Top 20:\n" + "\n".join(lines[:20])
            return f"Found {len(lines)} files matching '{query}':\n" + "\n".join(lines)
        return "Search failed: " + (proc.stderr or "").strip()
    except Exception as exc:
        return "Search failed: " + str(exc)

def _tool_weather(args: Dict[str, Any]) -> str:
    if not device.is_online():
        return "I can't check the weather right now because the Mac is offline."
    try:
        proc = _run(["curl", "-s", "wttr.in/?format=3"], timeout=10)
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout.strip()
        return "Couldn't fetch the weather right now."
    except Exception:
        return "Couldn't fetch the weather right now."

