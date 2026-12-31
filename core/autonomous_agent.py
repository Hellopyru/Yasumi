"""Yasumi's multi-engine autonomous executor.

A plan→act loop: the model proposes ONE step at a time, tagged with the engine
it should run on, we execute it, feed the real result back, and repeat until
the goal is done. Four engines cover "fully automate a task on this Mac":

  PWSH:  PowerShell 7 (pwsh)  — structured/system work: files, JSON/CSV, HTTP,
                                registry-style config, cross-platform scripting.
  OSA:   osascript            — driving APPS: Notes, Mail, Finder, Safari,
                                System Events keystrokes, Music, Messages, etc.
  BASH:  /bin/bash            — quick unix glue.
  PY:    python3              — logic, parsing, and Yasumi's own web research.

SAFETY POSTURE
--------------
This runs model-authored code. Two guardrails, always on:

1. Entry gate. The `autonomous_agent` tool is in _CONFIRM_TOOLS (core/yasumi),
   so launching the loop shows the user one Allow/Deny with the goal. That
   click is the consent for the whole run.
2. Destructive blocklist. Every proposed step is screened (bash AND PowerShell
   destructive patterns) before it runs; a match is refused and fed back so the
   model reroutes. Irreversible ops (recursive delete, disk format, shutdown,
   permission wipes, piping the net into a shell) never execute.

Execution is LIVE by default — the user asked for full automation and consented
at the entry gate. Set YASUMI_AUTONOMOUS_LIVE=0 to force a rehearsal (dry-run:
every step is planned and shown but nothing runs), or pass dry_run=True to the
tool. A hard iteration cap and per-step timeout bound every run.
"""

from __future__ import annotations

import os
import re
import subprocess
from typing import Any, Callable, Dict, List, Optional, Tuple

# destructive / irreversible patterns — screened case-insensitively against
# every proposed step regardless of engine. Covers unix AND PowerShell.
_DANGEROUS = (
    "rm -rf", "rm -fr", "rm -r ", "mkfs", "dd if=", ":(){", "shutdown",
    "reboot", "halt", "> /dev/", "sudo rm", "diskutil erase", "diskutil "
    "reformat", "killall", "chmod -r 000", "chmod 000", "chown -r",
    "/dev/sda", "/dev/disk", "format ", "> /dev/sda", "fdisk",
    "curl | sh", "curl|sh", "wget | sh", "wget|sh", "| bash", "|bash",
    "| sh", "|sh ", "eval $(", "launchctl unload", "csrutil disable",
    "spctl --master-disable", "defaults delete", "> ~/.ssh", "rm -f ~",
    "remove-item -recurse -force", "remove-item -force -recurse",
    "remove-item -r -force", "ri -recurse -force", "rm -recurse -force",
    "format-volume", "clear-disk", "clear-content", "remove-partition",
    "stop-computer", "restart-computer", "remove-item -path / ",
    "remove-item env:", "set-executionpolicy unrestricted",
    "invoke-expression (invoke-webrequest", "iex (iwr", "iex(iwr",
    "iex (new-object net.webclient", "get-childitem / -recurse | remove-item",
)

_MAX_ITERATIONS = 10
_STEP_TIMEOUT = 90


def _is_live() -> bool:
    v = str(os.environ.get("YASUMI_AUTONOMOUS_LIVE", "")).strip().lower()
    # LIVE by default; only an explicit 0/false/off forces rehearsal
    return v not in ("0", "false", "off", "no")


def _pwsh_path() -> str:
    for p in ("/usr/local/bin/pwsh", "/opt/homebrew/bin/pwsh", "/usr/bin/pwsh"):
        if os.path.exists(p):
            return p
    try:
        r = subprocess.run(["which", "pwsh"], capture_output=True, text=True,
                           timeout=5)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except Exception:
        pass
    return ""


_SYSTEM_PROMPT = (
    "You are Yasumi's autonomous executor on macOS. Achieve the user's goal by "
    "proposing ONE step at a time. Prefix EVERY step with its engine tag:\n"
    "  PWSH: <PowerShell 7 script>   — files, JSON/CSV, HTTP, system info, "
    "structured data. PowerShell is your default for anything data- or "
    "file-shaped.\n"
    "  OSA: <AppleScript/JXA>        — to control APPS (Notes, Mail, Finder, "
    "Safari, Music, Messages, System Events keystrokes). This is how you "
    "'perform tasks within an app'.\n"
    "  BASH: <shell command>         — quick unix glue.\n"
    "  PY: <python3 code>            — logic/parsing; for facts you lack use "
    "PY: from core.web_research import perform_background_research as R; "
    "print(R('your query')).\n\n"
    "Rules:\n"
    "- Output ONLY the tagged step, nothing else — no prose, no markdown "
    "fences.\n"
    "- One concrete, minimal, inspectable step per turn. Read the result "
    "before the next step and adapt if it failed.\n"
    "- Never propose anything destructive or irreversible (recursive delete, "
    "disk format, shutdown, permission wipes). Prefer reversible actions.\n"
    "- Never guess an ambiguous target (a specific contact, an unclear file). "
    "If unsure, output a step that LISTS options instead of acting.\n"
    "- When the goal is fully accomplished and verified by prior output, reply "
    "with exactly TASK_COMPLETE."
)

# (tag, engine) — order matters only for display
_TAG_RE = re.compile(r"^\s*(PWSH|OSA|BASH|PY|SH|POWERSHELL|APPLESCRIPT|PYTHON|"
                     r"SHELL)\s*[:\-]\s*", re.I)
_TAG_ENGINE = {
    "pwsh": "pwsh", "powershell": "pwsh",
    "osa": "osa", "applescript": "osa",
    "bash": "bash", "sh": "bash", "shell": "bash",
    "py": "py", "python": "py",
}


def _classify(step: str) -> Tuple[str, str]:
    """Return (engine, code). Uses the explicit tag; falls back to heuristics
    so an untagged step still runs on a sensible engine."""
    m = _TAG_RE.match(step)
    if m:
        engine = _TAG_ENGINE.get(m.group(1).lower(), "bash")
        return engine, step[m.end():].strip()
    low = step.lower()
    # heuristic fallback (untagged)
    if low.startswith(("tell application", "osascript")) or "applescript" in low:
        return "osa", step
    if re.search(r"\b(get-|set-|new-|remove-item|write-host|\$psversion|"
                 r"invoke-restmethod|convertto-json|convertfrom-json)\b", low):
        return "pwsh", step
    if step.lstrip().startswith(("import ", "from ", "print(")):
        return "py", step
    return "bash", step


_DANGEROUS_REGEXES = (
    (re.compile(r"\b(?:remove-item|ri|del)\b(?=.*\s-(?:recurse|r)\b)(?=.*\s-force\b)", re.I),
     "recursive forced Remove-Item"),
    (re.compile(r"\brm\s+(?:-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r)\b", re.I),
     "rm -rf"),
)


def _blocked(step: str) -> Optional[str]:
    low = re.sub(r"\s+", " ", step.lower())
    hit = next((d for d in _DANGEROUS if d in low), None)
    if hit:
        return hit
    for pat, label in _DANGEROUS_REGEXES:
        if pat.search(low):
            return label
    return None


class AutonomousAgentLoop:
    def __init__(self, config: Dict[str, Any],
                 emit: Optional[Callable[[Dict[str, Any]], None]] = None,
                 dry_run: Optional[bool] = None) -> None:
        self.config = config
        self.emit = emit or (lambda ev: None)
        # explicit dry_run arg wins; else env (live by default)
        self.live = (not dry_run) if dry_run is not None else _is_live()
        self.max_iterations = _MAX_ITERATIONS

    def _execute(self, engine: str, code: str) -> Dict[str, Any]:
        try:
            if engine == "pwsh":
                pwsh = _pwsh_path()
                if not pwsh:
                    return {"ok": False, "out": "",
                            "err": "PowerShell 7 (pwsh) is not installed. "
                                   "Install: brew install --cask powershell.",
                            "code": -1}
                argv = [pwsh, "-NoProfile", "-NonInteractive", "-Command", code]
                proc = subprocess.run(argv, capture_output=True, text=True,
                                      timeout=_STEP_TIMEOUT)
            elif engine == "osa":
                # allow either a raw osascript invocation or bare AppleScript
                if code.lstrip().startswith("osascript"):
                    proc = subprocess.run(code, shell=True, capture_output=True,
                                          text=True, timeout=_STEP_TIMEOUT)
                else:
                    proc = subprocess.run(["osascript", "-e", code],
                                          capture_output=True, text=True,
                                          timeout=_STEP_TIMEOUT)
            elif engine == "py":
                proc = subprocess.run(["python3", "-c", code],
                                      capture_output=True, text=True,
                                      timeout=_STEP_TIMEOUT)
            else:
                proc = subprocess.run(code, shell=True, capture_output=True,
                                      text=True, timeout=_STEP_TIMEOUT)
            return {"ok": proc.returncode == 0,
                    "out": (proc.stdout or "").strip()[:2000],
                    "err": (proc.stderr or "").strip()[:1000],
                    "code": proc.returncode}
        except subprocess.TimeoutExpired:
            return {"ok": False, "out": "", "err": "timed out after %ds"
                    % _STEP_TIMEOUT, "code": -1}
        except Exception as exc:
            return {"ok": False, "out": "", "err": str(exc), "code": -1}

    def execute_autonomous_goal(self, goal: str, llm_client) -> str:
        mode = "LIVE" if self.live else "DRY-RUN"
        history = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": "Goal: %s" % goal},
        ]
        transcript: List[str] = []
        completed = False
        ran = 0
        last_ok = True

        for iteration in range(1, self.max_iterations + 1):
            response = ""
            for ev in llm_client.chat(history):
                if ev.get("type") == "token":
                    response += ev.get("text", "")
            step = response.strip().strip("`").strip()
            if not step:
                break
            if "TASK_COMPLETE" in step.upper():
                completed = True
                break

            history.append({"role": "assistant", "content": step})
            engine, code = _classify(step)
            self.emit({"type": "tool", "name": "autonomous_step",
                       "args": {"engine": engine, "code": code[:400]}})

            hit = _blocked(code)
            if hit:
                fb = ("REFUSED: destructive pattern '%s'. Propose a safe, "
                      "reversible alternative." % hit)
                transcript.append("[%s] %s\n  BLOCKED (%s)"
                                  % (engine, code[:160], hit))
                self.emit({"type": "tool_result", "name": "autonomous_step",
                           "result": "blocked destructive step: %s" % hit})
                history.append({"role": "user", "content": fb})
                last_ok = False
                continue

            if not self.live:
                fb = ("[dry-run] NOT executed. Assume it ran; propose the NEXT "
                      "step or reply TASK_COMPLETE.")
                transcript.append("[%s] %s\n  (dry-run)" % (engine, code[:160]))
                self.emit({"type": "tool_result", "name": "autonomous_step",
                           "result": "[dry-run] %s: %s" % (engine, code[:120])})
                history.append({"role": "user", "content": fb})
                continue

            res = self._execute(engine, code)
            ran += 1
            last_ok = res["ok"]
            fb = "Exit=%s\nOutput: %s\nError: %s" % (
                res["code"], res["out"], res["err"])
            transcript.append("[%s] %s\n  exit=%s %s"
                              % (engine, code[:160], res["code"],
                                 "ok" if res["ok"] else "FAILED"))
            self.emit({"type": "tool_result", "name": "autonomous_step",
                       "result": ("ok" if res["ok"] else "failed")
                                 + " [%s]: %s" % (engine, code[:100])})
            history.append({"role": "user", "content": fb})

        # honest verdict — never a hard-coded success
        if completed and (last_ok or not self.live):
            status = "completed"
        elif completed:
            status = "reported complete, but the last step failed — review it"
        elif ran == 0 and self.live:
            status = "no concrete step ran"
        else:
            status = ("stopped after %d step(s) without an explicit "
                      "TASK_COMPLETE" % (ran or iteration))

        steps = "\n".join(transcript) if transcript else "(no steps proposed)"
        out = "[autonomous %s] Goal: %s\nStatus: %s\n\nSteps:\n%s" % (
            mode, goal, status, steps)
        if not self.live:
            out += ("\n\nThis was a REHEARSAL — nothing ran. To execute, "
                    "relaunch without dry-run (or unset YASUMI_AUTONOMOUS_LIVE=0).")
        return out


def run_autonomous_loop(goal: str, config: Dict[str, Any], llm_client,
                        emit: Optional[Callable[[Dict[str, Any]], None]] = None,
                        dry_run: Optional[bool] = None) -> str:
    return AutonomousAgentLoop(config, emit=emit, dry_run=dry_run
                               ).execute_autonomous_goal(goal, llm_client)
