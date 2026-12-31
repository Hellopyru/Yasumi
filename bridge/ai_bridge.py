#!/usr/bin/env python3
"""AI -> PowerShell messaging bridge.

Takes a natural-language request ("send a message to +1555… saying I'll be
late"), uses an LLM to pull out the phone number and message body, then hands
them to AI-Bridge.ps1, which sends the text through Messages.app.

Parser backends, tried in order under --provider auto:
  1. gemini — needs `pip install google-genai` and GEMINI_API_KEY (or
     GOOGLE_API_KEY) in the environment; skipped silently otherwise.
  2. ollama — the local engine Yasumi already runs on (qwen2.5:7b).
  3. regex  — offline last resort; handles "message/text <number> saying …".

Usage:
  python ai_bridge.py "send a message to +1234567890 saying I will be late" --dry-run
  python ai_bridge.py --phone +1234567890 --message "on my way" --yes
"""

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PS1_PATH = SCRIPT_DIR / "AI-Bridge.ps1"

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:7b")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")

# digits with optional +, allowing common separators in the middle
PHONE_RE = re.compile(r"^\+?[0-9][0-9\s\-().]{4,18}[0-9]$")

EXTRACT_PROMPT = (
    "Extract the destination phone number and the message body from this "
    "request:\n\n{req}\n\n"
    "Respond with ONLY a JSON object — no prose, no code fences — exactly "
    'like: {{"phone": "+15551234567", "message": "the text to send"}}\n'
    "The message should be what the sender wants said, phrased as the "
    'natural first-person text itself (e.g. "I will be late today"). '
    "If either field is missing from the request, use null for it."
)


def extract_json(text):
    """Pull the first JSON object out of an LLM reply, tolerating code
    fences and single-quoted pseudo-JSON."""
    if not text:
        return None
    text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip())
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return None
    blob = match.group(0)
    try:
        data = json.loads(blob)
    except ValueError:
        try:
            data = ast.literal_eval(blob)
        except (ValueError, SyntaxError):
            return None
    return data if isinstance(data, dict) else None


def _fields(data):
    if not data:
        return None
    phone = data.get("phone") or data.get("phone_number")
    message = data.get("message") or data.get("text")
    if not phone or not message:
        return None
    return {"phone": str(phone).strip(), "message": str(message).strip()}


def parse_with_gemini(request):
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        return None
    try:
        from google import genai
    except ImportError:
        print("note: GEMINI_API_KEY is set but google-genai isn't installed "
              "(pip install google-genai); trying the next backend.",
              file=sys.stderr)
        return None
    try:
        client = genai.Client()
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=EXTRACT_PROMPT.format(req=request),
        )
        return _fields(extract_json(response.text or ""))
    except Exception as exc:
        print("note: Gemini parse failed (%s); trying the next backend." % exc,
              file=sys.stderr)
        return None


def parse_with_ollama(request):
    payload = json.dumps({
        "model": OLLAMA_MODEL,
        "messages": [{"role": "user",
                      "content": EXTRACT_PROMPT.format(req=request)}],
        "format": "json",
        "stream": False,
        "options": {"temperature": 0},
    }).encode()
    req = urllib.request.Request(
        OLLAMA_URL.rstrip("/") + "/api/chat", data=payload,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = json.load(resp)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print("note: Ollama parse failed (%s); trying the next backend." % exc,
              file=sys.stderr)
        return None
    content = (body.get("message") or {}).get("content", "")
    return _fields(extract_json(content))


def parse_with_regex(request):
    phone_match = re.search(r"\+?\d[\d\s\-().]{4,18}\d", request)
    msg_match = re.search(
        r"(?:saying|says|that says|telling (?:them|her|him))\s+(.+?)\s*[.?!]?\s*$",
        request, re.I)
    if not phone_match or not msg_match:
        return None
    return {"phone": phone_match.group(0).strip(),
            "message": msg_match.group(1).strip()}


def parse_with_native(request):
    try:
        from core.native_ai.models.slm_router import SLMRouter
        from core.native_ai.gbnf_compiler import compile_pydantic_to_gbnf
        from pydantic import BaseModel
        
        class ExtractSchema(BaseModel):
            phone: str
            message: str

        schema_gbnf = compile_pydantic_to_gbnf(ExtractSchema)
        slm = SLMRouter()
        
        response = slm.generate(
            prompt=EXTRACT_PROMPT.format(req=request),
            grammar=schema_gbnf,
            max_tokens=256
        )
        return _fields(extract_json(response))
    except Exception as exc:
        print("note: Native parse failed (%s); trying the next backend." % exc,
              file=sys.stderr)
        return None


PARSERS = {
    "native": parse_with_native,
    "gemini": parse_with_gemini,
    "ollama": parse_with_ollama,
    "regex": parse_with_regex,
}


def ask_ai_to_parse_request(request, provider="auto"):
    """Return ({'phone': …, 'message': …}, backend_name) or (None, None)."""
    order = ["native", "gemini", "ollama", "regex"] if provider == "auto" else [provider]
    for name in order:
        parsed = PARSERS[name](request)
        if parsed:
            return parsed, name
    return None, None


def execute_powershell_bridge(phone, message, dry_run=False):
    """Run AI-Bridge.ps1. Values travel via environment variables because
    pwsh -File parses any argument that starts with '-' as a parameter
    name, which would break on messages like '- running late -'."""
    if not PS1_PATH.exists():
        return 1, "AI-Bridge.ps1 not found next to this script (%s)" % PS1_PATH
    cmd = ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(PS1_PATH)]
    if dry_run:
        cmd.append("-DryRun")
    env = dict(os.environ, AI_BRIDGE_PHONE=phone, AI_BRIDGE_MESSAGE=message)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True,
                                timeout=60, env=env)
    except FileNotFoundError:
        return 1, ("PowerShell (pwsh) isn't installed. "
                   "brew install --cask powershell")
    except subprocess.TimeoutExpired:
        return 1, "PowerShell timed out after 60s."
    output = (result.stdout.strip() + "\n" + result.stderr.strip()).strip()
    return result.returncode, output


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Parse a natural-language request with an LLM and send "
                    "the extracted message via Messages.app.")
    ap.add_argument("request", nargs="?",
                    help="natural-language request to parse")
    ap.add_argument("--phone", help="skip AI parsing: destination number")
    ap.add_argument("--message", help="skip AI parsing: message body")
    ap.add_argument("--provider", choices=["auto", "native", "gemini", "ollama", "regex"],
                    default="auto", help="which parser backend to use")
    ap.add_argument("--dry-run", action="store_true",
                    help="show what would be sent without sending")
    ap.add_argument("--yes", action="store_true",
                    help="send without the interactive confirmation")
    args = ap.parse_args(argv)

    if args.phone and args.message:
        phone, message = args.phone.strip(), args.message.strip()
        backend = "manual"
    else:
        if not args.request:
            ap.error("give a request to parse, or both --phone and --message")
        parsed, backend = ask_ai_to_parse_request(args.request, args.provider)
        if not parsed:
            print("Couldn't extract a phone number and message from that "
                  "request.", file=sys.stderr)
            return 1
        phone, message = parsed["phone"], parsed["message"]

    if not PHONE_RE.match(phone):
        print("Extracted phone number doesn't look valid: %r" % phone,
              file=sys.stderr)
        return 1
    if not message:
        print("Extracted an empty message; nothing to send.", file=sys.stderr)
        return 1

    print("parsed via %s -> phone: %s | message: %r" % (backend, phone, message))

    if not args.dry_run and not args.yes:
        if not sys.stdin.isatty():
            print("Refusing to send without confirmation in non-interactive "
                  "mode; re-run with --yes (or --dry-run).", file=sys.stderr)
            return 1
        answer = input("Send it? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            print("Not sent.")
            return 0

    code, output = execute_powershell_bridge(phone, message,
                                             dry_run=args.dry_run)
    if output:
        print(output)
    return code


if __name__ == "__main__":
    sys.exit(main())
