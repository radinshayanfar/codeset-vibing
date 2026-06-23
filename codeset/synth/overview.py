"""Synthesize the repo-level overview that becomes AGENTS.md / CLAUDE.md.

Feeds the per-file descriptions + repo signals (key files by churn, build/test
config) to the model and asks for a structured overview: architecture, key files,
key behaviors, commands, conventions, gotchas.
"""
from __future__ import annotations

import os
import sys

from .llm import ask_json, LLMError


def _detect_commands(root: str) -> list[str]:
    hints = []
    files = set(os.listdir(root)) if os.path.isdir(root) else set()
    if "pyproject.toml" in files or "setup.py" in files or "setup.cfg" in files:
        hints.append("Python project (pip/poetry); tests usually via `pytest`")
    if "Makefile" in files:
        hints.append("Makefile present — check `make` targets for test/lint")
    if "package.json" in files:
        hints.append("Node project — see package.json scripts (`npm test`, etc.)")
    if "go.mod" in files:
        hints.append("Go module — `go test ./...`")
    if "Cargo.toml" in files:
        hints.append("Rust crate — `cargo test`")
    return hints


def synthesize_overview(
    root: str,
    repo_name: str,
    file_summaries: list[dict],
    key_files: list[str],
    model: str | None = None,
) -> dict:
    """Return structured overview fields for AGENTS.md."""
    summary_block = []
    for fs in file_summaries:
        desc = (fs.get("description") or "").split("\n")[0][:240]
        summary_block.append(f"- {fs['path']}: {desc}")

    command_hints = _detect_commands(root)
    prompt = f"""You are writing the top-level AGENTS.md/CLAUDE.md for the repository "{repo_name}".
This is the high-level orientation an AI coding agent reads at the start of every session.

Per-file summaries (most important files first):
{os.linesep.join(summary_block)}

Build/test hints detected: {", ".join(command_hints) or "none"}
Most-churned files (maintenance hot spots): {", ".join(key_files[:8])}

Return ONE JSON object (no prose, no code fence) with EXACTLY these keys:
{{
  "one_liner": "single sentence describing what this project is",
  "architecture": "1-2 paragraphs on how the pieces fit together and data flows, grounded in the summaries",
  "key_files": [{{"path": "...", "role": "one line on its responsibility"}}],
  "key_behaviors": ["3-6 important end-to-end behaviors/contracts of the system"],
  "commands": [{{"purpose": "test|build|lint|run", "command": "the shell command", "note": "optional"}}],
  "conventions": ["project-specific conventions an agent must follow"],
  "gotchas": ["non-obvious traps, tight coupling, or invariants that are easy to violate"]
}}

Rules:
- Only reference files that appear in the summaries.
- For commands, prefer ones implied by the build/test hints; if unsure, say so in the note. Do not invent commands that clearly don't apply.
- Keep every item terse and specific."""

    try:
        return ask_json(prompt, model=model, timeout=180, label="repo overview")
    except LLMError as e:
        sys.stderr.write(f"[codeset] overview synthesis failed: {e}\n")
        return {
            "one_liner": repo_name,
            "architecture": "",
            "key_files": [{"path": p, "role": ""} for p in key_files[:10]],
            "key_behaviors": [],
            "commands": [],
            "conventions": [],
            "gotchas": [],
        }
