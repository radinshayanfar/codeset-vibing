"""Thin wrapper around `claude -p` that returns parsed JSON.

We ask the model to emit a single JSON object and extract it robustly (the CLI's
`--output-format json` wraps the assistant text under `.result`). All synthesis
in this project goes through `ask_json`.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys


class LLMError(RuntimeError):
    pass


def _extract_json(text: str) -> dict:
    text = text.strip()
    # Strip a ```json ... ``` fence if present.
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Fall back to the first balanced {...} block.
    start = text.find("{")
    if start == -1:
        raise LLMError(f"no JSON object in model output: {text[:200]!r}")
    depth = 0
    for i in range(start, len(text)):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start : i + 1])
    raise LLMError("unbalanced JSON in model output")


def ask_json(
    prompt: str,
    *,
    model: str | None = None,
    timeout: int = 150,
    max_retries: int = 2,
    label: str = "",
) -> dict:
    """Run `claude -p` and return the model's JSON response as a dict."""
    cmd = ["claude", "-p", prompt, "--output-format", "json"]
    if model:
        cmd += ["--model", model]

    last_err: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=timeout, errors="replace"
            )
        except subprocess.TimeoutExpired as e:
            last_err = e
            sys.stderr.write(
                f"[codeset] claude -p timed out after {timeout}s"
                f"{f' ({label})' if label else ''} — attempt {attempt + 1}\n"
            )
            continue
        if proc.returncode != 0:
            last_err = LLMError(f"claude exited {proc.returncode}: {proc.stderr[:300]}")
            continue
        try:
            envelope = json.loads(proc.stdout)
            inner = envelope.get("result", proc.stdout)
        except json.JSONDecodeError:
            inner = proc.stdout
        try:
            return _extract_json(inner)
        except (LLMError, json.JSONDecodeError) as e:
            last_err = e
            continue
    raise LLMError(f"claude -p failed after {max_retries + 1} attempts: {last_err}")
