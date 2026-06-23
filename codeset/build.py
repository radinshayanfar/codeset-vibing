"""Orchestrator: turn a git repo into AGENTS.md + a per-file knowledge base.

Pipeline:
  1. Clone (or use local) repo.
  2. Deterministic extraction: git history, co-change, constructs, caller graph, tests.
  3. Select the highest-signal source files.
  4. LLM synthesis (concurrent): per-file knowledge records.
  5. LLM synthesis: repo overview.
  6. Emit artifacts: .claude/docs/knowledge.json, .claude/docs/get_context.py, AGENTS.md, CLAUDE.md.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed

from .extract import git_history, ast_index, tests_map, selectfiles
from .synth.per_file import synthesize_file
from .synth.overview import synthesize_overview
from .render import render_agents_md


def _log(msg: str) -> None:
    sys.stderr.write(f"[codeset] {msg}\n")
    sys.stderr.flush()


def clone_repo(source: str, workdir: str) -> str:
    """Return a path to a local clone (or the source itself if already local)."""
    if os.path.isdir(source) and os.path.isdir(os.path.join(source, ".git")):
        _log(f"using local repo {source}")
        return source
    dest = os.path.join(workdir, "repo")
    _log(f"cloning {source} ...")
    # Partial clone: full commit history (needed for mining) without all blobs.
    subprocess.run(
        ["git", "clone", "--filter=blob:none", source, dest],
        check=True, capture_output=True, text=True,
    )
    return dest


def repo_name_of(source: str) -> str:
    base = source.rstrip("/").split("/")[-1]
    return base[:-4] if base.endswith(".git") else base


def build(
    source: str,
    out_dir: str,
    *,
    max_files: int = 40,
    concurrency: int = 6,
    model: str | None = None,
    keep_clone: bool = False,
) -> dict:
    workdir = tempfile.mkdtemp(prefix="codeset-")
    try:
        repo = clone_repo(source, workdir)
        name = repo_name_of(source)

        # --- Deterministic extraction -------------------------------------
        _log("mining git history ...")
        commits = git_history.all_commits(repo)
        history = git_history.per_file_history(commits)
        churn = git_history.churn(commits)
        cochange = git_history.cochange(commits)

        _log("classifying files ...")
        source_files, test_files = selectfiles.classify(repo)
        _log(f"{len(source_files)} source files, {len(test_files)} test files")

        _log("extracting constructs ...")
        constructs = ast_index.extract_constructs(repo, source_files + test_files)
        _log("building caller graph ...")
        ast_index.build_caller_graph(repo, source_files + test_files, constructs)

        _log("mapping tests ...")
        tests = tests_map.map_tests(repo, source_files, test_files, constructs)

        selected = selectfiles.rank_for_analysis(
            source_files, churn, cochange, constructs, max_files
        )
        _log(f"selected {len(selected)} files for synthesis")

        # --- Assemble per-file facts --------------------------------------
        facts_by_file = {}
        for rel in selected:
            facts_by_file[rel] = {
                "commits": history.get(rel, []),
                "constructs": [c.to_dict() for c in constructs.get(rel, [])],
                "cochange": cochange.get(rel, []),
                "tests": tests.get(rel, {}),
            }

        # --- LLM synthesis: per file (concurrent) -------------------------
        records: dict[str, dict] = {}
        _log(f"synthesizing per-file knowledge with claude -p (concurrency={concurrency}) ...")
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futs = {
                pool.submit(synthesize_file, rel, repo, facts_by_file[rel], model): rel
                for rel in selected
            }
            done = 0
            for fut in as_completed(futs):
                rel = futs[fut]
                try:
                    records[rel] = fut.result()
                except Exception as e:  # keep going; one bad file shouldn't abort
                    _log(f"  ! {rel}: {e}")
                done += 1
                _log(f"  ({done}/{len(selected)}) {rel}")

        # --- LLM synthesis: repo overview ---------------------------------
        _log("synthesizing repo overview ...")
        ordered = [records[r] for r in selected if r in records]
        key_files = [f for f, _ in churn.most_common() if f in set(selected)][:12] or selected[:12]
        overview = synthesize_overview(repo, name, ordered, key_files, model)

        # --- Emit artifacts ----------------------------------------------
        knowledge = {
            "repo": overview | {"name": name},
            "files": records,
            "meta": {
                "source": source,
                "files_analyzed": len(records),
                "total_source_files": len(source_files),
                "commits_mined": len(commits),
            },
        }
        _write_artifacts(out_dir, name, overview, knowledge)
        _log(f"done -> {out_dir}")
        return knowledge
    finally:
        if not keep_clone:
            shutil.rmtree(workdir, ignore_errors=True)


def _write_artifacts(out_dir: str, name: str, overview: dict, knowledge: dict) -> None:
    docs = os.path.join(out_dir, ".claude", "docs")
    os.makedirs(docs, exist_ok=True)

    with open(os.path.join(docs, "knowledge.json"), "w", encoding="utf-8") as fh:
        json.dump(knowledge, fh, indent=2, ensure_ascii=False)

    template = os.path.join(os.path.dirname(__file__), "..", "templates", "get_context.py")
    shutil.copyfile(os.path.abspath(template), os.path.join(docs, "get_context.py"))
    os.chmod(os.path.join(docs, "get_context.py"), 0o755)

    agents = render_agents_md(name, overview)
    with open(os.path.join(out_dir, "AGENTS.md"), "w", encoding="utf-8") as fh:
        fh.write(agents)
    # CLAUDE.md mirrors AGENTS.md so both ecosystems pick it up.
    with open(os.path.join(out_dir, "CLAUDE.md"), "w", encoding="utf-8") as fh:
        fh.write(agents)
