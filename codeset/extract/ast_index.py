"""Static analysis: extract per-file constructs and a cross-file caller graph.

For Python we use the stdlib `ast` module to find definitions (functions, classes,
module-level constants) and then walk every file to find references to those
symbols, recording the caller file and line numbers. This reproduces Codeset's
"Key Constructs ... called at lines" signal.

Non-Python files get a lightweight regex-based definition pass and a grep-style
reference pass so the pipeline still produces useful callers for other languages.
"""
from __future__ import annotations

import ast
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field


@dataclass
class Construct:
    name: str
    kind: str  # "function" | "method" | "class" | "constant"
    file: str
    lineno: int
    signature: str = ""
    docstring: str = ""
    # caller file -> sorted line numbers
    callers: dict[str, list[int]] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "kind": self.kind,
            "lineno": self.lineno,
            "signature": self.signature,
            "docstring": self.docstring,
            "callers": [
                {"file": f, "lines": lines}
                for f, lines in sorted(self.callers.items())
            ],
        }


def _is_constant_name(name: str) -> bool:
    return name.isupper() and len(name) > 1


def _py_defs(path: str, rel: str, source: str) -> list[Construct]:
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError:
        return []
    out: list[Construct] = []

    def sig(node: ast.AST) -> str:
        try:
            args = ast.unparse(node.args)  # type: ignore[attr-defined]
            return f"{node.name}({args})"  # type: ignore[attr-defined]
        except Exception:
            return getattr(node, "name", "")

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(Construct(node.name, "function", rel, node.lineno,
                                  sig(node), ast.get_docstring(node) or ""))
        elif isinstance(node, ast.ClassDef):
            out.append(Construct(node.name, "class", rel, node.lineno,
                                  f"class {node.name}", ast.get_docstring(node) or ""))
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if sub.name.startswith("__"):
                        continue
                    out.append(Construct(sub.name, "method", rel, sub.lineno, sig(sub),
                                         ast.get_docstring(sub) or ""))
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and _is_constant_name(tgt.id):
                    out.append(Construct(tgt.id, "constant", rel, node.lineno))
    return out


_DEF_PATTERNS = [
    # JS/TS
    re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)"),
    re.compile(r"^\s*(?:export\s+)?(?:default\s+)?class\s+([A-Za-z_$][\w$]*)"),
    re.compile(r"^\s*(?:export\s+)?const\s+([A-Z_][A-Z0-9_]+)\s*="),
    # Go / Rust / C-like
    re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)"),
    re.compile(r"^\s*(?:pub\s+)?fn\s+([A-Za-z_]\w*)"),
]


def _generic_defs(rel: str, source: str) -> list[Construct]:
    out: list[Construct] = []
    seen: set[str] = set()
    for i, line in enumerate(source.splitlines(), 1):
        for pat in _DEF_PATTERNS:
            m = pat.match(line)
            if m:
                name = m.group(1)
                if name in seen:
                    continue
                seen.add(name)
                kind = "class" if "class" in line else (
                    "constant" if name.isupper() else "function")
                out.append(Construct(name, kind, rel, i, line.strip()[:120]))
    return out


def extract_constructs(root: str, files: list[str]) -> dict[str, list[Construct]]:
    """rel path -> constructs defined in that file."""
    by_file: dict[str, list[Construct]] = {}
    for rel in files:
        path = os.path.join(root, rel)
        try:
            source = open(path, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        if rel.endswith(".py"):
            defs = _py_defs(path, rel, source)
        else:
            defs = _generic_defs(rel, source)
        if defs:
            by_file[rel] = defs
    return by_file


# Identifiers we never treat as meaningful symbols when building the caller graph.
_STOPWORDS = {
    "self", "cls", "None", "True", "False", "len", "str", "int", "list", "dict",
    "set", "tuple", "print", "super", "type", "id", "open", "range", "min", "max",
    "i", "j", "k", "n", "x", "y", "f", "e", "s", "_", "value", "name", "data",
}


def build_caller_graph(
    root: str,
    files: list[str],
    constructs_by_file: dict[str, list[Construct]],
) -> None:
    """Populate `.callers` on every Construct by scanning references in all files.

    A reference counts when a file mentions the symbol name on a line other than
    its own definition. For Python we resolve precisely via AST Name/Attribute
    nodes; for other files we fall back to word-boundary text search.
    """
    # Map symbol name -> the constructs that share it (usually one).
    by_name: dict[str, list[Construct]] = defaultdict(list)
    for defs in constructs_by_file.values():
        for c in defs:
            if c.name in _STOPWORDS:
                continue
            by_name[c.name].append(c)
    if not by_name:
        return

    targets = set(by_name)
    line_acc: dict[int, dict[str, set[int]]] = {}

    for rel in files:
        path = os.path.join(root, rel)
        try:
            source = open(path, encoding="utf-8", errors="replace").read()
        except OSError:
            continue

        hits: dict[str, set[int]] = defaultdict(set)
        if rel.endswith(".py"):
            try:
                tree = ast.parse(source, filename=path)
            except SyntaxError:
                tree = None
            if tree is not None:
                for node in ast.walk(tree):
                    nm = None
                    if isinstance(node, ast.Name):
                        nm = node.id
                    elif isinstance(node, ast.Attribute):
                        nm = node.attr
                    if nm in targets:
                        hits[nm].add(getattr(node, "lineno", 0))
        else:
            for i, line in enumerate(source.splitlines(), 1):
                for nm in targets:
                    if re.search(rf"\b{re.escape(nm)}\b", line):
                        hits[nm].add(i)

        for nm, lines in hits.items():
            for c in by_name[nm]:
                # Skip the definition's own line in its own file.
                clean = {ln for ln in lines if not (rel == c.file and ln == c.lineno)}
                if clean:
                    c.callers.setdefault(rel, [])
                    c.callers[rel] = sorted(set(c.callers[rel]) | clean)
