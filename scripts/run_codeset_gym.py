#!/usr/bin/env python3
"""Run the codeset pipeline over the local codeset-gym repos.

Each repo in --repos-dir is a local git clone checked out (detached) at its
dataset base_commit. We run `python -m codeset <repo> --out <out>/<instance_id>`
for each, producing that repo's AGENTS.md + per-file knowledge base. Because
codeset only mines `git log HEAD`, the analysis never sees commits past the base.

Features:
  - Resumable: a repo whose output already has a non-empty knowledge.json is
    skipped (use --force to redo).
  - Shardable: --shard i/n processes only every n-th repo (index % n == i). This
    is how the parallel wrapper splits work across workers; sharding + resume
    makes overlapping/duplicate runs safe.
  - Per-repo timeout with process-group kill so a stuck `claude -p` can't wedge
    the whole run.
  - Per-shard JSONL results log under <out>/_results_shard<i>of<n>.jsonl.

Usage:
  python scripts/run_codeset_gym.py                         # all repos, sequential
  python scripts/run_codeset_gym.py --shard 0/2             # first half (worker 0)
  python scripts/run_codeset_gym.py --limit 3 --model haiku # quick smoke test
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import shutil
import subprocess
import sys
import time

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _kill_group(proc: subprocess.Popen) -> None:
    """SIGKILL the child's entire process group (codeset + its claude -p kids)."""
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, OSError):
        pass
    try:
        proc.wait(timeout=10)
    except Exception:
        pass


def _cleanup_partial(out_repo: str, repo_path: str) -> None:
    """Undo a half-finished repo: drop partial output, restore the source repo.

    codeset only reads the source repo, but we reset+clean it anyway so an
    interrupt always leaves gym-repos/<id> pristine at its base commit and never
    leaves a corrupt knowledge.json behind to confuse the resume check.
    """
    shutil.rmtree(out_repo, ignore_errors=True)
    if os.path.isdir(os.path.join(repo_path, ".git")):
        subprocess.run(["git", "-C", repo_path, "reset", "--hard", "--quiet"],
                       capture_output=True)
        subprocess.run(["git", "-C", repo_path, "clean", "-fdq"], capture_output=True)


def list_repos(repos_dir: str) -> list[str]:
    out = []
    for name in sorted(os.listdir(repos_dir)):
        path = os.path.join(repos_dir, name)
        if os.path.isdir(os.path.join(path, ".git")):
            out.append(name)
    return out


def already_done(out_repo: str) -> bool:
    kb = os.path.join(out_repo, ".claude", "docs", "knowledge.json")
    try:
        return os.path.getsize(kb) > 2  # non-empty JSON
    except OSError:
        return False


def run_one(instance_id: str, repo_path: str, out_repo: str, args) -> dict:
    """Run codeset on one repo; return a result record."""
    os.makedirs(out_repo, exist_ok=True)
    log_path = os.path.join(out_repo, "build.log")
    cmd = [
        sys.executable, "-m", "codeset", repo_path,
        "--out", out_repo,
        "--max-files", str(args.max_files),
        "--concurrency", str(args.concurrency),
    ]
    if args.model:
        cmd += ["--model", args.model]

    start = time.time()
    rec = {"instance_id": instance_id, "status": "", "secs": 0.0}
    with open(log_path, "w") as log:
        # New session/process group so we can kill codeset + its claude -p
        # grandchildren as a unit (on timeout OR interrupt).
        proc = subprocess.Popen(
            cmd, cwd=PROJECT_ROOT, stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            proc.wait(timeout=args.timeout)
            rec["status"] = "ok" if proc.returncode == 0 else f"exit{proc.returncode}"
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            rec["status"] = "timeout"
        except KeyboardInterrupt:
            # Ctrl-C / SIGTERM mid-repo: stop the running claude processes, then
            # discard this repo's partial output and restore the source repo.
            _kill_group(proc)
            _cleanup_partial(out_repo, repo_path)
            raise
    rec["secs"] = round(time.time() - start, 1)

    # Capture how many files got knowledge, for a quick quality signal.
    kb = os.path.join(out_repo, ".claude", "docs", "knowledge.json")
    try:
        data = json.load(open(kb))
        rec["files_analyzed"] = data.get("meta", {}).get("files_analyzed", 0)
        rec["commits_mined"] = data.get("meta", {}).get("commits_mined", 0)
    except Exception:
        rec["files_analyzed"] = 0
    return rec


def parse_shard(spec: str) -> tuple[int, int]:
    i, n = spec.split("/")
    i, n = int(i), int(n)
    if not (0 <= i < n):
        raise ValueError(f"bad --shard {spec}: need 0 <= i < n")
    return i, n


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    # Defaults come from env vars (so `MODEL=opus python3 ...` works, matching the
    # parallel wrapper); an explicit flag always overrides the env var.
    p.add_argument("--repos-dir", default=os.environ.get("REPOS_DIR", os.path.join(PROJECT_ROOT, "gym-repos")))
    p.add_argument("--out-dir", default=os.environ.get("OUT_DIR", os.path.join(PROJECT_ROOT, "gym-out")))
    p.add_argument("--model", default=os.environ.get("MODEL", "haiku"),
                   help="model for claude -p (default: $MODEL or haiku)")
    p.add_argument("--max-files", type=int, default=int(os.environ.get("MAX_FILES", 40)))
    p.add_argument("--concurrency", type=int, default=int(os.environ.get("CONCURRENCY", 4)),
                   help="per-repo parallel claude -p calls (default: $CONCURRENCY or 4)")
    p.add_argument("--timeout", type=int, default=int(os.environ.get("TIMEOUT", 2400)),
                   help="per-repo timeout in seconds (default: $TIMEOUT or 2400)")
    p.add_argument("--shard", default="0/1", help="process every n-th repo: i/n")
    p.add_argument("--limit", type=int, default=0, help="only process first N (after sharding)")
    p.add_argument("--force", action="store_true", help="re-run even if output exists")
    args = p.parse_args(argv)

    # Turn SIGTERM (sent by the parallel wrapper's trap) into the same
    # KeyboardInterrupt path that Ctrl-C (SIGINT) already triggers, so a
    # mid-repo stop always runs the cleanup in run_one.
    def _raise_interrupt(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, _raise_interrupt)

    shard_i, shard_n = parse_shard(args.shard)
    os.makedirs(args.out_dir, exist_ok=True)
    tag = f"[shard {shard_i}/{shard_n}]" if shard_n > 1 else "[run]"

    repos = list_repos(args.repos_dir)
    mine = [r for idx, r in enumerate(repos) if idx % shard_n == shard_i]
    if args.limit:
        mine = mine[: args.limit]

    results_path = os.path.join(args.out_dir, f"_results_shard{shard_i}of{shard_n}.jsonl")
    print(f"{tag} {len(mine)}/{len(repos)} repos -> {args.out_dir} "
          f"(model={args.model}, max_files={args.max_files}, concurrency={args.concurrency})",
          flush=True)

    done = skipped = failed = 0
    interrupted = None
    t0 = time.time()
    with open(results_path, "a") as results:
        for n, instance_id in enumerate(mine, 1):
            out_repo = os.path.join(args.out_dir, instance_id)
            if not args.force and already_done(out_repo):
                skipped += 1
                print(f"{tag} ({n}/{len(mine)}) SKIP {instance_id} (already done)", flush=True)
                continue
            repo_path = os.path.join(args.repos_dir, instance_id)
            print(f"{tag} ({n}/{len(mine)}) RUN  {instance_id} ...", flush=True)
            try:
                rec = run_one(instance_id, repo_path, out_repo, args)
            except KeyboardInterrupt:
                # run_one already killed the claude processes and reset this
                # repo's partial output + git state. Stop the loop cleanly.
                interrupted = instance_id
                break
            results.write(json.dumps(rec) + "\n")
            results.flush()
            if rec["status"] == "ok":
                done += 1
            else:
                failed += 1
            print(f"{tag} ({n}/{len(mine)}) {rec['status'].upper():8} {instance_id} "
                  f"[{rec.get('files_analyzed','?')} files, {rec['secs']}s]", flush=True)

    elapsed = round(time.time() - t0, 1)
    if interrupted:
        print(f"{tag} INTERRUPTED during {interrupted}: stopped its claude run, "
              f"discarded partial output, reset repo. "
              f"ok={done} failed={failed} skipped={skipped} in {elapsed}s "
              f"(re-run to resume)", flush=True)
        return 130
    print(f"{tag} DONE: ok={done} failed={failed} skipped={skipped} "
          f"in {elapsed}s -> {results_path}", flush=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
