#!/usr/bin/env bash
# Run the codeset gym over all 150 repos using TWO parallel workers.
#
# Each worker is an independent `run_codeset_gym.py` process handling a disjoint
# shard (worker 0 -> shard 0/2, worker 1 -> shard 1/2), so together they cover
# every repo exactly once. Sharding + the resume check make this safe to
# re-launch: finished repos are skipped.
#
# Total concurrent `claude -p` calls ≈ 2 × per-repo concurrency, so keep
# CONCURRENCY modest. Tune via env vars:
#
#   MODEL=haiku MAX_FILES=40 CONCURRENCY=4 TIMEOUT=2400 \
#       scripts/run_codeset_gym_parallel.sh
#
# Logs: gym-out/worker0.log, gym-out/worker1.log
# Results: gym-out/_results_shard0of2.jsonl, _results_shard1of2.jsonl
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="${OUT_DIR:-$ROOT/gym-out}"
MODEL="${MODEL:-haiku}"
MAX_FILES="${MAX_FILES:-40}"
CONCURRENCY="${CONCURRENCY:-4}"
TIMEOUT="${TIMEOUT:-2400}"
WORKERS=2

mkdir -p "$OUT_DIR"

common_args=(
  --out-dir "$OUT_DIR"
  --model "$MODEL"
  --max-files "$MAX_FILES"
  --concurrency "$CONCURRENCY"
  --timeout "$TIMEOUT"
)

echo "Launching $WORKERS workers (model=$MODEL, max_files=$MAX_FILES, per-repo concurrency=$CONCURRENCY)"
pids=()
for i in $(seq 0 $((WORKERS - 1))); do
  log="$OUT_DIR/worker${i}.log"
  echo "  worker $i -> shard $i/$WORKERS  (log: $log)"
  python3 "$ROOT/scripts/run_codeset_gym.py" --shard "$i/$WORKERS" "${common_args[@]}" \
      > "$log" 2>&1 &
  pids+=($!)
done

# Forward Ctrl-C / TERM to the workers. SIGTERM triggers each worker's cleanup
# (kill the running claude processes, discard partial output, reset the repo).
trap 'echo "stopping workers (cleaning up in-flight repos)..."; kill -TERM "${pids[@]}" 2>/dev/null || true' INT TERM

echo "worker PIDs: ${pids[*]}"
echo "Tail progress with:  tail -f $OUT_DIR/worker0.log $OUT_DIR/worker1.log"

rc=0
for pid in "${pids[@]}"; do
  wait "$pid" || rc=1
done
# After an interrupt the per-pid waits can return early; block until every worker
# has actually exited (finished its cleanup) before printing the summary.
wait 2>/dev/null || true

echo
echo "=== combined results ==="
cat "$OUT_DIR"/_results_shard*of${WORKERS}.jsonl 2>/dev/null | python3 -c '
import sys, json, collections
c = collections.Counter()
secs = 0.0
n = 0
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    r = json.loads(line)
    c[r["status"]] += 1
    secs += r.get("secs", 0)
    n += 1
print(f"repos processed: {n}")
for k, v in sorted(c.items()):
    print(f"  {k}: {v}")
print(f"total compute time: {secs/60:.1f} min")
' || echo "(no results yet)"

exit $rc
