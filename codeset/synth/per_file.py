"""Synthesize a per-file knowledge record from deterministic signal + file source.

The deterministic extractors give us the *facts* (commits, constructs, callers,
co-changes, tests). The LLM's job is to turn those facts into the *narrative*
Codeset surfaces: a description, historical insights (root cause / solution),
pitfalls, an edit checklist, and a reading guide. We merge both: deterministic
data stays authoritative for line numbers and commit hashes; the model fills the
prose and reasoning.
"""
from __future__ import annotations

import os
import sys

from .llm import ask_json, LLMError

MAX_SOURCE_CHARS = 16000
MAX_COMMITS_IN_PROMPT = 18


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = text[: int(limit * 0.7)]
    tail = text[-int(limit * 0.3):]
    return f"{head}\n\n... [truncated {len(text) - limit} chars] ...\n\n{tail}"


def _dossier(rel: str, root: str, facts: dict) -> str:
    path = os.path.join(root, rel)
    try:
        source = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        source = ""

    commits = facts.get("commits", [])[:MAX_COMMITS_IN_PROMPT]
    commit_lines = []
    for c in commits:
        line = f"- {c['hash']} ({c.get('date','')}): {c['subject']}"
        body = (c.get("body") or "").strip()
        if body:
            line += "\n    " + body.replace("\n", "\n    ")[:600]
        commit_lines.append(line)

    constructs = facts.get("constructs", [])
    construct_lines = []
    for c in constructs:
        ncallers = sum(len(x["lines"]) for x in c["callers"])
        nfiles = len(c["callers"])
        construct_lines.append(
            f"- {c['name']} ({c['kind']}, line {c['lineno']}): "
            f"{ncallers} references across {nfiles} file(s). "
            f"{(c.get('docstring') or '').splitlines()[0][:140] if c.get('docstring') else ''}"
        )

    cochange = facts.get("cochange", [])
    cochange_lines = [f"- {c['file']} ({c['shared_commits']} shared commits)" for c in cochange]

    tests = facts.get("tests", {})
    test_blurb = ""
    if tests:
        test_blurb = (
            "Test files: " + ", ".join(tests.get("files", [])[:12]) + "\n"
            "Test functions: " + ", ".join(tests.get("functions", [])[:20])
        )

    return f"""FILE: {rel}

=== SOURCE CODE ===
{_truncate(source, MAX_SOURCE_CHARS)}

=== GIT HISTORY (commits that touched this file, newest first) ===
{os.linesep.join(commit_lines) or "(no recorded history)"}

=== CONSTRUCTS DEFINED HERE (with reference counts) ===
{os.linesep.join(construct_lines) or "(none extracted)"}

=== FILES THAT CO-CHANGE WITH THIS FILE ===
{os.linesep.join(cochange_lines) or "(none)"}

=== TESTS EXERCISING THIS FILE ===
{test_blurb or "(none mapped)"}
"""


_SCHEMA_INSTRUCTION = """You are building a per-file knowledge base for an AI coding agent that will edit this file later.
Using the source, git history, constructs, co-change data, and tests above, return ONE JSON object (no prose, no code fence) with EXACTLY these keys:

{
  "description": "2 short paragraphs: what this file is responsible for and the non-obvious design decisions/contracts a future editor must respect. Ground every claim in the provided material.",
  "edit_checklist": {
    "data_constants": ["specific constants/data structures in THIS file an editor must keep consistent, each as 'NAME: what to preserve'"],
    "warning": "one short sentence flagging the single biggest risk when editing this file, or '' if none"
  },
  "historical_insights": [
    {
      "category": "one word like Parsing/Concurrency/API/Validation/Performance/Security/Config",
      "title": "short past problem this file was involved in",
      "problem": "what went wrong (from commit messages/bodies)",
      "root_cause": "why it happened",
      "solution": "how it was fixed",
      "commits": ["short hashes from the history that relate"],
      "constructs": ["construct names in this file involved"]
    }
  ],
  "pitfalls": [
    {"description": "a mistake an editor could easily make here", "consequence": "what breaks", "prevention": "how to avoid it"}
  ],
  "semantic_overview": {
    "tags": ["3-6 lowercase topic tags"],
    "entities": ["key domain entities this file deals with"],
    "capabilities": ["3-5 short 'verb phrase' statements of what this file does"]
  },
  "construct_notes": {"CONSTRUCT_NAME": "one sentence on why it matters / what callers rely on"},
  "related_notes": {"path/to/related_file": {"relation": "why they co-change", "check": "what to verify in the related file if you edit this one"}},
  "reading_guide": {
    "start": "the single construct/section to read first",
    "key": ["construct: why it's central"],
    "skip": "what can be skipped on a first pass, or ''"
  }
}

Rules:
- Derive historical_insights ONLY from the supplied commit messages; if history is empty, return [].
- Use ONLY construct names and file paths that appear in the material above.
- Be concrete and terse. No filler. Prefer specifics (names, constants, behaviors) over generalities."""


def synthesize_file(rel: str, root: str, facts: dict, model: str | None = None) -> dict:
    """Return the merged knowledge record for one file (deterministic + LLM)."""
    prompt = _dossier(rel, root, facts) + "\n\n" + _SCHEMA_INSTRUCTION
    try:
        llm = ask_json(prompt, model=model, label=rel)
    except LLMError as e:
        sys.stderr.write(f"[codeset] synthesis failed for {rel}: {e}\n")
        llm = {}

    # Merge LLM construct rationale into deterministic constructs (keep line nums).
    notes = llm.get("construct_notes", {}) or {}
    constructs = []
    for c in facts.get("constructs", []):
        c = dict(c)
        c["rationale"] = notes.get(c["name"], "")
        constructs.append(c)

    related_notes = llm.get("related_notes", {}) or {}
    related = []
    for co in facts.get("cochange", []):
        info = related_notes.get(co["file"], {})
        related.append({
            "file": co["file"],
            "shared_commits": co["shared_commits"],
            "relation": info.get("relation", ""),
            "check": info.get("check", ""),
        })

    return {
        "path": rel,
        "description": llm.get("description", ""),
        "edit_checklist": {
            "tests_to_run": _tests_to_run(facts.get("tests", {})),
            "data_constants": (llm.get("edit_checklist") or {}).get("data_constants", []),
            "warning": (llm.get("edit_checklist") or {}).get("warning", ""),
        },
        "historical_insights": llm.get("historical_insights", []),
        "key_constructs": constructs,
        "tests": facts.get("tests", {}),
        "related_files": related,
        "semantic_overview": llm.get("semantic_overview", {}),
        "pitfalls": llm.get("pitfalls", []),
        "reading_guide": llm.get("reading_guide", {}),
    }


def _tests_to_run(tests: dict) -> list[str]:
    files = tests.get("files", [])
    cmds = []
    for f in files[:4]:
        if f.endswith(".py"):
            cmds.append(f"pytest -q {f}")
        elif f.endswith(".go"):
            cmds.append(f"go test ./{os.path.dirname(f)}/...")
        elif f.endswith((".js", ".ts", ".jsx", ".tsx")):
            cmds.append(f"npx jest {f}")
    return cmds or (["pytest -q"] if any(f.endswith(".py") for f in files) else [])
