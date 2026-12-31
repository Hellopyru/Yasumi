import ast
import os
import re
import tokenize
import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", "build", "dist"}


class OssReadinessTests(unittest.TestCase):
    def test_osi_license_and_community_health_files_exist(self) -> None:
        license_path = REPO_ROOT / "LICENSE"
        self.assertTrue(license_path.is_file())
        license_text = license_path.read_text(encoding="utf-8")
        self.assertIn("MIT License", license_text)
        self.assertIn("Permission is hereby granted, free of charge", license_text)

        for rel in (
            "README.md",
            "pyproject.toml",
            "SECURITY.md",
            "CONTRIBUTING.md",
            "CODE_OF_CONDUCT.md",
            "CHANGELOG.md",
            ".github/workflows/ci.yml",
            ".github/workflows/scorecard.yml",
            ".github/dependabot.yml",
        ):
            self.assertTrue((REPO_ROOT / rel).is_file(), f"Missing OSS file: {rel}")

    def test_default_config_is_safe_by_default(self) -> None:
        cfg = yaml.safe_load((REPO_ROOT / "config.yaml").read_text(encoding="utf-8"))
        self.assertEqual(cfg["server"]["host"], "127.0.0.1")
        self.assertFalse(cfg["capabilities"]["shell_commands"])

    def test_no_compiled_binaries_in_repo(self) -> None:
        forbidden_ext = {".dylib", ".so", ".dll", ".exe", ".docx"}
        found = []
        for dp, dn, fn in os.walk(REPO_ROOT):
            dn[:] = [d for d in dn if d not in SKIP_DIRS]
            for name in fn:
                p = Path(dp) / name
                if p.suffix.lower() in forbidden_ext or name == "YasumiGUI":
                    found.append(str(p.relative_to(REPO_ROOT)))
        self.assertEqual(found, [], f"Compiled/binary artifacts found: {found}")

    def test_no_hardcoded_personal_paths(self) -> None:
        pattern = re.compile(r"/Users/[A-Za-z0-9._-]+|~/Downloads/Yasumi")
        hits = []
        for dp, dn, fn in os.walk(REPO_ROOT):
            dn[:] = [d for d in dn if d not in SKIP_DIRS]
            for name in fn:
                if not name.endswith((".py", ".sh", ".md", ".yaml", ".yml", ".toml", ".mm")):
                    continue
                p = Path(dp) / name
                if p.name in {"test_oss_readiness.py", "check_oss_eligibility.py"}:
                    continue
                text = p.read_text(encoding="utf-8", errors="replace")
                for idx, line in enumerate(text.splitlines(), 1):
                    if pattern.search(line):
                        hits.append(f"{p.relative_to(REPO_ROOT)}:{idx}")
        self.assertEqual(hits, [], f"Hardcoded personal paths found: {hits}")

    def test_all_python_files_parse_and_have_no_labeled_banner_comments(self) -> None:
        divider_re = re.compile(r"^#\s*[-=─═*#~_]{3,}\s*$")
        framed_re = re.compile(r"^#\s*(?:[-=─═]{2,}\s+\S|.*\s[-=─═]{3,}\s*$)")
        numbered_re = re.compile(r"^#\s*\d+[a-z]?[\.\)]\s+")

        banner_hits = []
        for dp, dn, fn in os.walk(REPO_ROOT):
            dn[:] = [d for d in dn if d not in SKIP_DIRS]
            for name in sorted(fn):
                if not name.endswith(".py"):
                    continue
                p = Path(dp) / name
                src = p.read_text(encoding="utf-8")
                ast.parse(src, filename=str(p))

                lines = src.splitlines()
                with p.open("rb") as fh:
                    for tok in tokenize.tokenize(fh.readline):
                        if tok.type != tokenize.COMMENT:
                            continue
                        ln, col = tok.start
                        if lines[ln - 1][:col].strip():
                            continue
                        s = tok.string.strip()
                        if divider_re.match(s) or framed_re.match(s) or numbered_re.match(s):
                            banner_hits.append(f"{p.relative_to(REPO_ROOT)}:{ln}: {s}")

        self.assertEqual(banner_hits, [], f"Useless labeled '#' banners found: {banner_hits}")


if __name__ == "__main__":
    unittest.main()
