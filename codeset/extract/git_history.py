"""Mine git history for per-file commit logs and co-change relationships.

This is pure deterministic extraction: no LLM. It produces the raw signal that
the synthesis step later turns into "Historical Insights" and "Related Files".
"""
from __future__ import annotations

import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass, field

# Record/field separators unlikely to appear in commit text.
_REC = "\x1e"
_FLD = "\x1f"


def _git(repo: str, *args: str) -> str:
    out = subprocess.run(
        ["git", "-C", repo, *args],
        capture_output=True,
        text=True,
        errors="replace",
    )
    return out.stdout


@dataclass
class Commit:
    hash: str
    short: str
    subject: str
    body: str
    date: str
    author: str
    files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "hash": self.short,
            "subject": self.subject,
            "body": self.body.strip(),
            "date": self.date,
        }


def all_commits(repo: str, max_commits: int = 4000) -> list[Commit]:
    """Return commits (newest first) with the list of files each touched.

    IMPORTANT — no time-travel: we log from ``HEAD`` only (never ``--all``), so
    only commits that are ancestors of the currently checked-out commit are
    mined. For a repo checked out at a base commit (e.g. a SWE-bench task), this
    guarantees we never see future commits — the fix, later releases, or commits
    on other branches — which would leak the solution. The revision is passed
    explicitly so this cannot regress if git's default ever changes.

    Layout per record (record separator leads, so the file list that --name-only
    appends stays attached to its own commit):

        \x1e<hash>\x1f<short>\x1f<subject>\x1f<body>\x1f<date>\x1f<author>\x1f
        file1
        file2
    """
    fmt = _REC + _FLD.join(["%H", "%h", "%s", "%b", "%ad", "%an"]) + _FLD
    raw = _git(
        repo,
        "log",
        "HEAD",  # explicit: only ancestors of the checked-out commit, never --all
        f"--max-count={max_commits}",
        "--date=short",
        "--name-only",
        f"--pretty=format:{fmt}",
    )
    commits: list[Commit] = []
    for chunk in raw.split(_REC):
        if not chunk.strip():
            continue
        # 6 header fields then the file blob; body (field 4) may contain newlines
        # but never the \x1f field separator, so split is unambiguous.
        parts = chunk.split(_FLD)
        if len(parts) < 7:
            continue
        h, short, subject, body, date, author = parts[:6]
        files_blob = parts[6]
        files = [f for f in files_blob.splitlines() if f.strip()]
        commits.append(Commit(h, short, subject, body, date, author, files))
    return commits


def per_file_history(commits: list[Commit], max_per_file: int = 25) -> dict[str, list[dict]]:
    """Map each tracked file -> list of commits that touched it (newest first)."""
    history: dict[str, list[dict]] = defaultdict(list)
    for c in commits:
        for f in c.files:
            if len(history[f]) < max_per_file:
                history[f].append(c.to_dict())
    return dict(history)


def churn(commits: list[Commit]) -> Counter:
    """How many commits touched each file (a proxy for importance/maintenance heat)."""
    counter: Counter = Counter()
    for c in commits:
        for f in c.files:
            counter[f] += 1
    return counter


def cochange(commits: list[Commit], min_shared: int = 2, top_k: int = 8) -> dict[str, list[dict]]:
    """For each file, the other files it most often changed together with.

    Hidden coupling: files that move together in commits even when imports don't
    connect them. We ignore very large commits (likely mechanical/sweeping) so a
    single reformat doesn't fabricate coupling.
    """
    pair_counts: dict[tuple[str, str], int] = defaultdict(int)
    file_total: Counter = Counter()
    for c in commits:
        files = sorted(set(c.files))
        if len(files) < 2 or len(files) > 25:
            continue
        for f in files:
            file_total[f] += 1
        for i in range(len(files)):
            for j in range(i + 1, len(files)):
                pair_counts[(files[i], files[j])] += 1

    related: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for (a, b), n in pair_counts.items():
        if n < min_shared:
            continue
        related[a].append((b, n))
        related[b].append((a, n))

    result: dict[str, list[dict]] = {}
    for f, peers in related.items():
        peers.sort(key=lambda p: p[1], reverse=True)
        result[f] = [
            {"file": p, "shared_commits": n} for p, n in peers[:top_k]
        ]
    return result
