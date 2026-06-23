"""Walk a repo's tracked files and classify them into source / test / skip,
then rank source files by maintenance heat so we analyze the ones that matter.
"""
from __future__ import annotations

import os
import subprocess
from collections import Counter

from .tests_map import is_test_file

SOURCE_EXTS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".rb", ".java",
    ".kt", ".c", ".cc", ".cpp", ".h", ".hpp", ".cs", ".php", ".scala", ".swift",
}

# Path segments that are never project source worth analyzing.
SKIP_DIRS = {
    "node_modules", ".git", "vendor", "dist", "build", "__pycache__",
    ".venv", "venv", "env", ".tox", "site-packages", ".mypy_cache",
    ".pytest_cache", "migrations", "generated", "third_party", "examples",
    "docs", "doc", ".github", "fixtures",
}


def tracked_files(repo: str) -> list[str]:
    out = subprocess.run(
        ["git", "-C", repo, "ls-files"],
        capture_output=True, text=True, errors="replace",
    )
    return [f for f in out.stdout.splitlines() if f.strip()]


def _skip(rel: str) -> bool:
    parts = rel.replace("\\", "/").split("/")
    return any(p in SKIP_DIRS for p in parts[:-1])


def classify(repo: str) -> tuple[list[str], list[str]]:
    """Return (source_files, test_files), both excluding skip dirs."""
    source, tests = [], []
    for rel in tracked_files(repo):
        if _skip(rel):
            continue
        _, ext = os.path.splitext(rel)
        if ext not in SOURCE_EXTS:
            continue
        path = os.path.join(repo, rel)
        try:
            if os.path.getsize(path) > 400_000:  # skip generated/huge blobs
                continue
        except OSError:
            continue
        if is_test_file(rel):
            tests.append(rel)
        else:
            source.append(rel)
    return source, tests


def rank_for_analysis(
    source_files: list[str],
    churn: Counter,
    cochange: dict,
    constructs_by_file: dict,
    max_files: int,
) -> list[str]:
    """Pick the most informative source files to deeply analyze.

    Score = git churn + co-change connectivity + number of constructs. Files no
    other file calls and that never changed still get included until the cap is
    hit, but high-signal files come first.
    """
    def score(rel: str) -> tuple:
        ch = churn.get(rel, 0)
        co = len(cochange.get(rel, []))
        nc = len(constructs_by_file.get(rel, []))
        return (ch + co + nc, ch, nc, -len(rel))

    ranked = sorted(source_files, key=score, reverse=True)
    return ranked[:max_files]
