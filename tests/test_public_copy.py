from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from supervisor_public.model import LEGAL_TRANSITIONS  # noqa: E402
TEXT_SUFFIXES = {".md", ".py", ".toml", ".yml", ".yaml", ".ps1", ".txt", ".cfg", ".ini", ".json"}
SKIP_DIRS = {".git", "__pycache__", ".venv", "build", "dist", ".pytest_cache"}
ALLOWED_URL_HOSTS = {"docs.cloud.google.com"}

# Generic shapes only.  A list of private names would itself publish them.
LEAK_PATTERNS = {
    "windows user path": re.compile(r"[A-Za-z]:\\+Users\\+", re.IGNORECASE),
    "posix home path": re.compile(r"(?<![\w.])/(?:home|Users)/[A-Za-z0-9_.-]+"),
    "email address": re.compile(r"[\w.+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}"),
    "ipv4 address": re.compile(r"\b(?!127\.0\.0\.1\b)(?:\d{1,3}\.){3}\d{1,3}\b"),
    "private key block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "token prefix": re.compile(r"\b(?:ghp_|gho_|github_pat_|xox[abp]-|AKIA[0-9A-Z]{12})"),
}
URL = re.compile(r"https?://([^/\s\"'<>)]+)")


def public_text_files() -> list[Path]:
    files = []
    for path in sorted(ROOT.rglob("*")):
        if path.is_file() and path.suffix in TEXT_SUFFIXES and not SKIP_DIRS & set(path.parts):
            files.append(path)
    return files


class PublicCopyTests(unittest.TestCase):
    def test_readme_has_architecture_section_and_plain_wording(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("## Architecture", readme)
        self.assertIn("```", readme)
        self.assertNotIn("control plane", readme.lower())
        self.assertNotIn("reference implementation", readme.lower())

    def test_architecture_doc_exists_and_uses_mermaid(self) -> None:
        arch = (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
        self.assertIn("Supervisor", arch)
        self.assertIn("```mermaid", arch)
        self.assertNotIn("```text", arch)

    def test_banned_phrasing_absent_from_prose(self) -> None:
        for path in public_text_files():
            if path.name == Path(__file__).name:
                continue
            text = path.read_text(encoding="utf-8").lower()
            for phrase in ("control plane", "reference implementation"):
                with self.subTest(path=path.relative_to(ROOT).as_posix(), phrase=phrase):
                    self.assertNotIn(phrase, text)

    def test_no_identity_or_secret_shaped_content(self) -> None:
        for path in public_text_files():
            if path.name == Path(__file__).name:
                continue
            text = path.read_text(encoding="utf-8")
            rel = path.relative_to(ROOT).as_posix()
            for label, pattern in LEAK_PATTERNS.items():
                with self.subTest(path=rel, check=label):
                    self.assertIsNone(pattern.search(text), f"{label} in {rel}")
            for host in URL.findall(text):
                with self.subTest(path=rel, url_host=host):
                    self.assertIn(host.lower(), ALLOWED_URL_HOSTS)

    def test_lifecycle_diagrams_match_transition_table(self) -> None:
        expected = {(a.name, b.name) for a, targets in LEGAL_TRANSITIONS.items() for b in targets}
        edge = re.compile(r"^\s*([A-Z_]+) --> ([A-Z_]+) :", re.MULTILINE)
        for name in ("README.md", "docs/architecture.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            block = text[text.index("## Lifecycle" if name == "README.md" else "## State machine"):]
            block = block[block.index("```mermaid"):]
            block = block[: block.index("```", 3)]
            with self.subTest(doc=name):
                self.assertEqual(set(edge.findall(block)), expected)

    def test_no_forbidden_filenames(self) -> None:
        forbidden = re.compile(r"^(?:\.env(?:\..*)?|.*\.pem|.*\.key|id_rsa.*)$")
        for path in ROOT.rglob("*"):
            if path.is_file() and not SKIP_DIRS & set(path.parts):
                self.assertIsNone(forbidden.match(path.name), path.name)


if __name__ == "__main__":
    unittest.main()
