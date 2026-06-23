"""Map source files to the tests that exercise them.

Heuristics (deterministic):
  1. Import-based: a test file that imports module `foo.bar` is linked to the
     source file `foo/bar.py` (and to `foo/bar/__init__.py`).
  2. Name-based: `test_parser.py` <-> `parser.py`; `parser_test.go` <-> `parser.go`.
  3. Mention-based fallback: a test that references a construct defined in a
     source file is linked to it.
Also collects the test function names per test file.
"""
from __future__ import annotations

import ast
import os
import re
from collections import defaultdict


def is_test_file(rel: str) -> bool:
    base = os.path.basename(rel).lower()
    parts = rel.replace("\\", "/").lower().split("/")
    if any(p in ("test", "tests", "testing", "spec", "specs", "__tests__") for p in parts):
        return True
    return (
        base.startswith("test_")
        or base.endswith("_test.py")
        or base.endswith("_test.go")
        or base.endswith(".test.js")
        or base.endswith(".test.ts")
        or base.endswith(".spec.js")
        or base.endswith(".spec.ts")
        or "test" in base and base.endswith((".py", ".js", ".ts"))
    )


def _module_to_relpaths(module: str) -> list[str]:
    p = module.replace(".", "/")
    return [f"{p}.py", f"{p}/__init__.py"]


def _py_imports(source: str) -> set[str]:
    mods: set[str] = set()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return mods
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                mods.add(a.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
    return mods


def _py_test_functions(source: str) -> list[str]:
    fns: list[str] = []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return fns
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            fns.append(node.name)
    return fns


def map_tests(
    root: str,
    source_files: list[str],
    test_files: list[str],
    constructs_by_file: dict | None = None,
) -> dict[str, dict]:
    """Return source rel -> {"files": [...], "functions": [...]} of related tests."""
    source_set = set(source_files)
    # Construct name -> source file, for mention-based linking.
    name_to_src: dict[str, str] = {}
    if constructs_by_file:
        for src, defs in constructs_by_file.items():
            for c in defs:
                name_to_src.setdefault(c.name, src)

    links: dict[str, set[str]] = defaultdict(set)  # source -> set(test files)
    test_funcs: dict[str, list[str]] = {}

    for t in test_files:
        path = os.path.join(root, t)
        try:
            source = open(path, encoding="utf-8", errors="replace").read()
        except OSError:
            continue

        if t.endswith(".py"):
            test_funcs[t] = _py_test_functions(source)
            for mod in _py_imports(source):
                for cand in _module_to_relpaths(mod):
                    if cand in source_set:
                        links[cand].add(t)
        else:
            test_funcs[t] = re.findall(r"\b(?:func|def|it|test)\s+\(?\s*['\"]?(\w*[Tt]est\w*)", source)

        # Name-based pairing: strip test_ / _test / .test / .spec affixes.
        base = re.sub(r"(\.test|\.spec|_test)$", "", os.path.splitext(os.path.basename(t))[0])
        base = re.sub(r"^test_", "", base)
        for src in source_set:
            if os.path.splitext(os.path.basename(src))[0] == base:
                links[src].add(t)

        # Mention-based fallback for unresolved imports.
        for name, src in name_to_src.items():
            if len(name) > 3 and re.search(rf"\b{re.escape(name)}\b", source):
                links[src].add(t)

    result: dict[str, dict] = {}
    for src, tset in links.items():
        funcs: list[str] = []
        for t in sorted(tset):
            funcs.extend(test_funcs.get(t, []))
        result[src] = {
            "files": sorted(tset),
            "functions": sorted(set(funcs))[:25],
        }
    return result
