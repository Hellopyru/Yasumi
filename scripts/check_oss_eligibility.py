#!/usr/bin/env python3
"""Audit Yasumi against open-source hygiene standards and Claude for Open Source criteria.

Usage:
  python3 scripts/check_oss_eligibility.py
  python3 scripts/check_oss_eligibility.py --strict-local
  python3 scripts/check_oss_eligibility.py --user <github_handle> --repo <owner/repo> [--pypi yasumi]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tokenize
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", "build", "dist"}


def _http_json(url: str, token: Optional[str] = None) -> Tuple[Optional[Any], Optional[str]]:
    headers = {
        "User-Agent": "yasumi-oss-eligibility-audit/1.0",
        "Accept": "application/vnd.github+json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8")), None
    except urllib.error.HTTPError as exc:
        return None, f"HTTP {exc.code}: {exc.reason}"
    except Exception as exc:
        return None, str(exc)


def _git_remote_repo() -> Optional[str]:
    try:
        out = subprocess.check_output(
            ["git", "remote", "get-url", "origin"],
            cwd=str(REPO_ROOT),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except Exception:
        return None
    match = re.search(r"github\.com[:/]([^/]+/[^/.]+?)(?:\.git)?$", out)
    return match.group(1) if match else None


def check_local_hygiene() -> List[Tuple[str, bool, str]]:
    results: List[Tuple[str, bool, str]] = []

    license_file = REPO_ROOT / "LICENSE"
    has_osi_license = license_file.is_file() and (
        "MIT License" in license_file.read_text(encoding="utf-8", errors="replace")
        or "Apache License" in license_file.read_text(encoding="utf-8", errors="replace")
        or "GNU GENERAL PUBLIC LICENSE" in license_file.read_text(encoding="utf-8", errors="replace")
        or "BSD" in license_file.read_text(encoding="utf-8", errors="replace")
    )
    results.append((
        "OSI-approved LICENSE file",
        has_osi_license,
        "Found MIT LICENSE at repository root" if has_osi_license else "Missing OSI-approved LICENSE",
    ))

    required_files = [
        "README.md",
        "pyproject.toml",
        "SECURITY.md",
        "CONTRIBUTING.md",
        "CODE_OF_CONDUCT.md",
        "CHANGELOG.md",
        ".github/workflows/ci.yml",
        ".github/workflows/scorecard.yml",
        ".github/dependabot.yml",
    ]
    missing = [f for f in required_files if not (REPO_ROOT / f).is_file()]
    results.append((
        "OSS packaging, governance & CI files",
        not missing,
        "All core OSS, CI, Dependabot, and OpenSSF Scorecard files present"
        if not missing
        else f"Missing: {', '.join(missing)}",
    ))

    forbidden_ext = {".dylib", ".so", ".dll", ".exe", ".docx"}
    binaries: List[str] = []
    for dp, dn, fn in os.walk(REPO_ROOT):
        dn[:] = [d for d in dn if d not in SKIP_DIRS]
        for name in fn:
            p = Path(dp) / name
            if p.suffix.lower() in forbidden_ext or name == "YasumiGUI":
                binaries.append(str(p.relative_to(REPO_ROOT)))
    results.append((
        "Zero committed compiled binaries (OpenSSF Binary-Artifacts)",
        not binaries,
        "Clean — no compiled binaries tracked" if not binaries else f"Found: {', '.join(binaries)}",
    ))

    path_pat = re.compile(r"/Users/[A-Za-z0-9._-]+|~/Downloads/Yasumi")
    path_hits: List[str] = []
    for dp, dn, fn in os.walk(REPO_ROOT):
        dn[:] = [d for d in dn if d not in SKIP_DIRS]
        for name in fn:
            if not name.endswith((".py", ".sh", ".md", ".yaml", ".yml", ".toml", ".mm")):
                continue
            if name in {"check_oss_eligibility.py", "test_oss_readiness.py"}:
                continue
            p = Path(dp) / name
            for idx, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if path_pat.search(line):
                    path_hits.append(f"{p.relative_to(REPO_ROOT)}:{idx}")
    results.append((
        "Zero hardcoded personal filesystem paths",
        not path_hits,
        "Clean — portable across machines" if not path_hits else f"Found: {', '.join(path_hits[:5])}",
    ))

    divider_re = re.compile(r"^#\s*[-=─═*#~_]{3,}\s*$")
    framed_re = re.compile(r"^#\s*(?:[-=─═]{2,}\s+\S|.*\s[-=─═]{3,}\s*$)")
    numbered_re = re.compile(r"^#\s*\d+[a-z]?[\.\)]\s+")
    banner_hits: List[str] = []
    for dp, dn, fn in os.walk(REPO_ROOT):
        dn[:] = [d for d in dn if d not in SKIP_DIRS]
        for name in sorted(fn):
            if not name.endswith(".py"):
                continue
            p = Path(dp) / name
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            with p.open("rb") as fh:
                for tok in tokenize.tokenize(fh.readline):
                    if tok.type != tokenize.COMMENT:
                        continue
                    ln, col = tok.start
                    if lines[ln - 1][:col].strip():
                        continue
                    s = tok.string.strip()
                    if divider_re.match(s) or framed_re.match(s) or numbered_re.match(s):
                        banner_hits.append(f"{p.relative_to(REPO_ROOT)}:{ln}")
    results.append((
        "Zero useless labeled '#' banner comments",
        not banner_hits,
        "Clean — no decorative/numbered '#' banners"
        if not banner_hits
        else f"Found {len(banner_hits)} hits (e.g. {', '.join(banner_hits[:5])})",
    ))

    cfg_text = (REPO_ROOT / "config.yaml").read_text(encoding="utf-8", errors="replace")
    safe_shell = "shell_commands: false" in cfg_text and "host: 127.0.0.1" in cfg_text
    results.append((
        "Safe default config (loopback bind + shell_commands: false)",
        safe_shell,
        "Loopback 127.0.0.1 and shell_commands disabled by default"
        if safe_shell
        else "Check server.host and capabilities.shell_commands in config.yaml",
    ))

    tests_dir = REPO_ROOT / "tests"
    test_files = sorted(tests_dir.glob("test_*.py")) if tests_dir.is_dir() else []
    results.append((
        "Offline unit test suite present",
        len(test_files) >= 3,
        f"{len(test_files)} test modules in tests/",
    ))

    return results


def check_remote_claude_oss(
    user: Optional[str],
    repo: Optional[str],
    pypi: Optional[str],
    token: Optional[str],
) -> List[Tuple[str, str, str]]:
    rows: List[Tuple[str, str, str]] = []
    now = dt.datetime.now(dt.timezone.utc)

    if not user and repo and "/" in repo:
        user = repo.split("/", 1)[0]

    if user:
        udata, uerr = _http_json(f"https://api.github.com/users/{urllib.parse.quote(user)}", token)
        if udata and "created_at" in udata:
            created = dt.datetime.fromisoformat(udata["created_at"].replace("Z", "+00:00"))
            age_years = (now - created).days / 365.25
            rows.append((
                "Baseline: GitHub account >= 2 years old",
                "PASS" if age_years >= 2.0 else "FAIL",
                f"@{user} created {created.date()} ({age_years:.2f} years old)",
            ))
        else:
            rows.append(("Baseline: GitHub account >= 2 years old", "WARN", f"Could not query @{user}: {uerr}"))

        events, eerr = _http_json(
            f"https://api.github.com/users/{urllib.parse.quote(user)}/events/public?per_page=30",
            token,
        )
        cutoff_90d = now - dt.timedelta(days=90)
        recent_events = 0
        if isinstance(events, list):
            recent_events = sum(
                1 for e in events
                if "created_at" in e
                and dt.datetime.fromisoformat(e["created_at"].replace("Z", "+00:00")) >= cutoff_90d
            )
        recent_commits = 0
        if repo:
            since_90d = cutoff_90d.strftime("%Y-%m-%dT%H:%M:%SZ")
            cdata, _ = _http_json(
                f"https://api.github.com/repos/{repo}/commits?since={since_90d}&per_page=10",
                token,
            )
            if isinstance(cdata, list):
                recent_commits = len(cdata)
        if isinstance(events, list) or recent_commits > 0:
            has_recent = (recent_events > 0) or (recent_commits > 0)
            rows.append((
                "Baseline: Public GitHub activity in last 90 days",
                "PASS" if has_recent else "FAIL",
                f"{recent_events} public events, {recent_commits} recent commits on {repo or 'repo'} in last 90 days",
            ))
        else:
            rows.append(("Baseline: Public GitHub activity in last 90 days", "WARN", f"Could not query events: {eerr}"))

        since_12m = (now - dt.timedelta(days=365)).strftime("%Y-%m-%d")
        q = urllib.parse.quote(f"type:pr is:merged is:public author:{user} -user:{user} merged:>={since_12m}")
        pr_data, pr_err = _http_json(f"https://api.github.com/search/issues?q={q}&per_page=1", token)
        if isinstance(pr_data, dict) and "total_count" in pr_data:
            count = int(pr_data["total_count"])
            rows.append((
                "Track: 100+ merged external PRs (last 12 months)",
                "PASS" if count >= 100 else "GAP",
                f"{count} / 100 merged external PRs since {since_12m}",
            ))
        else:
            rows.append(("Track: 100+ merged external PRs (last 12 months)", "WARN", f"Could not query PRs: {pr_err}"))
    else:
        rows.append((
            "Baseline: GitHub account & 90-day public activity",
            "MANUAL",
            "Pass --user <github_handle> after pushing to GitHub to verify live",
        ))

    if repo:
        rdata, rerr = _http_json(f"https://api.github.com/repos/{repo}", token)
        if isinstance(rdata, dict) and "full_name" in rdata:
            spdx = (rdata.get("license") or {}).get("spdx_id")
            is_fork = bool(rdata.get("fork"))
            stars = int(rdata.get("stargazers_count") or 0)
            forks = int(rdata.get("forks_count") or 0)
            rows.append((
                "Baseline: Public non-fork repo with OSI license",
                "PASS" if (spdx and spdx != "NOASSERTION" and not is_fork and not rdata.get("private")) else "FAIL",
                f"{repo}: license={spdx}, fork={is_fork}, stars={stars}, forks={forks}",
            ))
        else:
            rows.append(("Baseline: Public GitHub repository", "FAIL", f"Repo {repo} not reachable: {rerr}"))

        sc_data, sc_err = _http_json(
            f"https://api.securityscorecards.dev/projects/github.com/{repo}",
            token=None,
        )
        if isinstance(sc_data, dict) and "score" in sc_data:
            rows.append((
                "OpenSSF Scorecard (supply-chain security hygiene)",
                "INFO",
                f"Scorecard score: {sc_data['score']}/10 (note: Claude OSS numeric track uses OpenSSF Criticality Score >= 0.4)",
            ))
        else:
            rows.append((
                "OpenSSF Scorecard / Criticality Score (>= 0.4)",
                "GAP",
                f"No published OpenSSF record yet for {repo} ({sc_err})",
            ))
    else:
        rows.append((
            "Public GitHub repository remote",
            "GAP",
            "No GitHub origin remote configured yet — create a public GitHub repo and push Yasumi",
        ))

    if pypi:
        pdata, perr = _http_json(
            f"https://pypistats.org/api/packages/{urllib.parse.quote(pypi)}/recent",
            token=None,
        )
        if isinstance(pdata, dict) and isinstance(pdata.get("data"), dict):
            monthly = int(pdata["data"].get("last_month") or 0)
            rows.append((
                "Track: 200,000+ monthly registry downloads",
                "PASS" if monthly >= 200_000 else "GAP",
                f"PyPI '{pypi}': {monthly:,} / 200,000 downloads last month",
            ))
        else:
            rows.append(("Track: 200,000+ monthly registry downloads", "GAP", f"PyPI '{pypi}' not found ({perr})"))
    else:
        rows.append((
            "Track: 200,000+ monthly registry downloads",
            "GAP",
            "Not yet published on PyPI (pass --pypi <pkg> once published)",
        ))

    return rows


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Audit Yasumi OSS readiness and Claude for Open Source eligibility.")
    parser.add_argument("--user", help="GitHub username to check via GitHub REST API")
    parser.add_argument("--repo", help="GitHub repository (owner/name); defaults to git origin if GitHub")
    parser.add_argument("--pypi", help="PyPI package name to check monthly download stats")
    parser.add_argument(
        "--strict-local",
        action="store_true",
        help="Exit non-zero if any local repository hygiene check fails (for CI)",
    )
    args = parser.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    repo = args.repo or _git_remote_repo()

    print("=== Local Open-Source Repository Readiness ===")
    local_results = check_local_hygiene()
    local_failures = 0
    for label, ok, detail in local_results:
        status = "PASS" if ok else "FAIL"
        if not ok:
            local_failures += 1
        print(f"[{status:6s}] {label}: {detail}")

    if not args.strict_local:
        print("\n=== Claude for Open Source Program Criteria (Remote / Ecosystem) ===")
        for label, status, detail in check_remote_claude_oss(args.user, repo, args.pypi, token):
            print(f"[{status:6s}] {label}: {detail}")

    return 1 if (args.strict_local and local_failures > 0) else 0


if __name__ == "__main__":
    sys.exit(main())
