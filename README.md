# codeset-vibing

An open reimplementation of [codeset.ai](https://codeset.ai): point it at a Git
repo and it mines the repo's **git history, AST, test suite, and co-change
patterns** into two artifacts that onboard an AI coding agent:

1. **`AGENTS.md` / `CLAUDE.md`** — a high-level orientation (architecture, key
   files, commands, conventions, gotchas) read at the start of every session.
2. **A per-file knowledge base** — queried on demand with
   `python .claude/docs/get_context.py <file>`, returning for that exact file:
   past bugs & root causes, an edit checklist (tests to run, constants to keep
   consistent), pitfalls with consequences, key constructs and **who calls them
   with line numbers**, and the files that **historically change together** with
   it (hidden coupling imports don't reveal).

The insight (from codeset) is that the most valuable onboarding knowledge —
*which files break together, how a function gets misused, what edge case bit you
last time* — lives in your git history and code structure, not your README. This
tool surfaces it automatically. No manual annotation.

## How it works

```
repo ──► deterministic extraction ──► LLM synthesis (claude -p) ──► artifacts
          │                             │
          ├ git history (per file)      ├ per-file: description, historical
          ├ co-change matrix            │   insights, pitfalls, edit checklist,
          ├ AST constructs + callers    │   semantic overview, reading guide
          ├ test → source mapping       └ repo: architecture, key files,
          └ file ranking (churn)            commands, conventions, gotchas
```

**Deterministic extractors** (pure Python, no LLM) produce the *facts* — exact
commit hashes, line numbers, caller locations, co-change counts. **`claude -p`**
turns those facts into the *narrative* (root cause, prevention, design
rationale). The two are merged: deterministic data stays authoritative for
anything verifiable; the model only writes prose grounded in the supplied facts.

The generated `get_context.py` is a standalone stdlib-only renderer; it ships
into the target repo alongside `knowledge.json` and just formats the knowledge
base — no network, no dependencies.

## Usage

```bash
# Analyze a GitHub repo (or a local clone) and write artifacts into ./out
python -m codeset https://github.com/owner/repo --out ./out

# Tunables
python -m codeset <repo> \
    --out ./out \
    --max-files 40 \           # how many high-signal files to deeply analyze
    --concurrency 6 \          # parallel claude -p calls
    --model claude-haiku-4-5   # model tier for synthesis
```

Then commit `AGENTS.md`, `CLAUDE.md`, and `.claude/docs/` into the target repo.
Any agent that reads `AGENTS.md`/`CLAUDE.md` will be instructed to run
`get_context.py` before editing a file.

### Querying the knowledge base

```bash
python .claude/docs/get_context.py src/parser.py   # context for one file
python .claude/docs/get_context.py .               # repo-level overview
python .claude/docs/get_context.py --list          # files with context
```

## Requirements

- Python 3.10+
- `git`
- The `claude` CLI (`claude -p` is used for synthesis)

## Layout

```
codeset/
  cli.py              entry point (python -m codeset)
  build.py            orchestrator
  extract/
    git_history.py    per-file commit log + co-change matrix
    ast_index.py      constructs + cross-file caller graph
    tests_map.py      test → source mapping
    selectfiles.py    classify + rank files by maintenance heat
  synth/
    llm.py            claude -p wrapper (returns JSON)
    per_file.py       per-file knowledge synthesis
    overview.py       repo overview synthesis
  render.py           AGENTS.md / CLAUDE.md renderer
templates/
  get_context.py      standalone renderer shipped into the target repo
```

## Differences from codeset.ai

This is a from-scratch reimplementation of the *concept*, not their code. The
output format of `get_context.py` mirrors what their public evaluation logs show
(Description / Edit Checklist / Historical Insights / Key Constructs / Tests /
Related Files / Semantic Overview / Pitfalls / Reading Guide). Caller graphs are
precise for Python (via `ast`) and best-effort regex-based for other languages.
