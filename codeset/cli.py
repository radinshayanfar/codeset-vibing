"""Command-line entry point.

    python -m codeset <repo-url-or-path> [--out DIR] [--max-files N] [--concurrency N] [--model NAME]

Points at a GitHub repo (or local clone) and emits AGENTS.md + a per-file
knowledge base queryable via `.claude/docs/get_context.py`.
"""
from __future__ import annotations

import argparse
import sys

from .build import build


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="codeset",
        description="Onboard your coding agent: mine a repo's git history, AST, "
                    "tests, and co-change patterns into AGENTS.md + a per-file knowledge base.",
    )
    p.add_argument("source", help="GitHub URL (https/ssh) or path to a local git repo")
    p.add_argument("--out", default=".", help="output directory for artifacts (default: cwd)")
    p.add_argument("--max-files", type=int, default=40,
                   help="max source files to deeply analyze (default: 40)")
    p.add_argument("--concurrency", type=int, default=6,
                   help="parallel claude -p calls (default: 6)")
    p.add_argument("--model", default=None,
                   help="model for claude -p (e.g. claude-haiku-4-5, claude-sonnet-4-6)")
    p.add_argument("--keep-clone", action="store_true",
                   help="don't delete the temporary clone (debugging)")
    args = p.parse_args(argv)

    try:
        build(
            args.source,
            args.out,
            max_files=args.max_files,
            concurrency=args.concurrency,
            model=args.model,
            keep_clone=args.keep_clone,
        )
    except KeyboardInterrupt:
        sys.stderr.write("\ninterrupted\n")
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
