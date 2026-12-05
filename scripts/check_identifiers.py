#!/usr/bin/env python3
"""Identifier sweep: personal or private data that must not ship in the plugin.

    python3 scripts/check_identifiers.py [PATH]          (default: the plugin folder)

It reads every text file of the tree (what git tracks or would track there, else a walk) and reports lines that
match a generic denylist: absolute home paths of a real user, personal e-mail addresses, GitHub noreply
addresses, Telegram chat ids, real tailnet names and secret-shaped strings. Private words (people, clients,
project names) are never written in this file: put them, comma separated, in ``$ARTIFACTS_SWEEP_TOKENS`` (for
example from your shell profile) and they are matched too, case-insensitively, as whole words.

Exit code 1 when something matched, 0 otherwise. ``scripts/prepare_release.py`` runs the same sweep on the
exported tree, and ``tests/test_identifiers.py`` runs the generic list on the plugin. The owner's release
checklist (``PUBLISHING.md``) and the export script are not part of a release and are skipped.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
ENV_TOKENS = "ARTIFACTS_SWEEP_TOKENS"

# Not part of an exported release (see prepare_release.EXCLUDE).
SKIP_FILES = {"PUBLISHING.md", "scripts/prepare_release.py"}
SKIP_PARTS = {".git", "__pycache__", "node_modules", ".pytest_cache", ".mypy_cache"}
TEXT_SUFFIXES = {".py", ".md", ".js", ".json", ".yaml", ".yml", ".html", ".css", ".txt", ".toml", ".sh", ".svg", ""}
MAX_BYTES = 4 * 1024 * 1024

# Placeholder user names the docs and tests use on purpose.
_PLACEHOLDERS = r"(?:u|x|me|you|user|username|name|runner|example|someone|alice|bob|ana)"

GENERIC = [
    (re.compile(rf"/home/(?!{_PLACEHOLDERS}\b)[a-z_][a-z0-9_.-]*/"), "absolute home path of a user"),
    (re.compile(rf"/Users/(?!{_PLACEHOLDERS}\b)[A-Za-z][A-Za-z0-9_.-]*/"), "absolute macOS home path of a user"),
    (re.compile(r"\b\d+\+[\w.-]+@users\.noreply\.github\.com\b"), "GitHub noreply address with a user id"),
    (re.compile(r"(?<![\w.+-])[\w.+-]+@(?!(?:example|test|invalid|localhost)\b)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*"
                r"\.(?!png\b|jpe?g\b|gif\b|webp\b|svg\b|avif\b|css\b|js\b)[A-Za-z]{2,}\b"), "e-mail address"),
    (re.compile(r"(?i)\btelegram\s*[:=]\s*-?\d{5,}"), "Telegram chat id"),
    (re.compile(r"(?<![\w-])-100\d{9,}\b"), "Telegram group id"),
    (re.compile(r"\btail[0-9a-f]{4,}\.ts\.net\b"), "real tailnet name"),
    (re.compile(r"\b(?:ghp|gho|ghs|ghu|github_pat)_[A-Za-z0-9_]{20,}"), "GitHub token"),
    (re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}"), "API key"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), "Slack token"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS access key"),
    (re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_-]{30,}"), "Telegram bot token"),
]


def private_patterns(raw: str | None = None) -> list[tuple[re.Pattern, str]]:
    """Whole-word, case-insensitive patterns for the private tokens in ``$ARTIFACTS_SWEEP_TOKENS``."""
    raw = os.environ.get(ENV_TOKENS, "") if raw is None else raw
    out = []
    for tok in (t.strip() for t in raw.split(",")):
        if tok:
            out.append((re.compile(rf"(?i)(?<![\w]){re.escape(tok)}(?![\w])"), "private token"))
    return out


def files(root: Path) -> list[Path]:
    try:
        res = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "-co", "--exclude-standard", "--", "."],
                             capture_output=True, text=True, check=True, timeout=60)
        rels = [r for r in res.stdout.split("\0") if r]
    except (OSError, subprocess.SubprocessError):
        rels = [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()]
    out = []
    for rel in sorted(set(rels)):
        p = root / rel
        if rel in SKIP_FILES or SKIP_PARTS.intersection(Path(rel).parts) or not p.is_file() or p.is_symlink():
            continue
        if p.suffix.lower() in TEXT_SUFFIXES:
            out.append(p)
    return out


def sweep(root: str | os.PathLike | None = None, patterns: list[tuple[re.Pattern, str]] | None = None) -> list[str]:
    """``["file:line: why: excerpt", ...]`` for every match under ``root``."""
    root = Path(root or PLUGIN_DIR).resolve()
    pats = GENERIC + private_patterns() if patterns is None else patterns
    found = []
    for path in files(root):
        try:
            with open(path, "rb") as fh:
                text = fh.read(MAX_BYTES).decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        rel = path.relative_to(root).as_posix()
        for no, line in enumerate(text.splitlines(), 1):
            for pattern, why in pats:
                if pattern.search(line):
                    found.append(f"{rel}:{no}: {why}: {line.strip()[:120]}")
                    break
    return found


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    root = Path(args[0]) if args else PLUGIN_DIR
    hits = sweep(root)
    extra = len(private_patterns())
    if hits:
        print(f"Identifier sweep of {root}: {len(hits)} match(es)"
              + (f" (generic list + {extra} private token(s))" if extra else " (generic list)"))
        print("\n".join(f"  {h}" for h in hits))
        return 1
    print(f"Identifier sweep of {root}: clean"
          + (f" (generic list + {extra} private token(s))" if extra else f" (generic list; set ${ENV_TOKENS} for private words)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
