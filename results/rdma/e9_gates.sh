#!/usr/bin/env bash
# E9 prerequisite gates 2 (tuned) and 3 (scales) for the rocksdb_merge backend
# (PREREGISTRATION.md, E9). Runs on pyke's NUMA node 1, the fallback pool's node, with one build
# for both designs. Prints one JSON line per measurement to stdout.
#
# Usage: e9_gates.sh BIN_DIR WORK_DIR
#   BIN_DIR holds lsm_compaction_server, lsm_compaction_bench and lsm_rpc_bench.
#   WORK_DIR is scratch space in memory (for example /dev/shm/$USER/e9gate); it is deleted.
#   GATES (environment) selects gates, default "2 3".
set -uo pipefail
bin=${1:?bin dir}
work=${2:?work dir}
rm -rf "$work"; mkdir -p "$work"
tick=$(getconf CLK_TCK)
cpu_of() { awk -v t="$tick" '{print ($14 + $15) / t}' "/proc/$1/stat"; }
start_server() { # cores engines socket
  numactl --physcpubind="$1" --membind=1 "$bin/lsm_compaction_server" --listen "unix://$3" \
    --backend rocksdb_merge --engines "$2" > "$work/server.out" 2> "$work/server.err" &
  server=$!
  for _ in $(seq 1 100); do grep -q '^listening ' "$work/server.out" 2>/dev/null && break; sleep 0.1; done
  endpoint=$(awk '/^listening /{print $2; exit}' "$work/server.out")
}
stop_server() { kill "$server" 2>/dev/null; wait "$server" 2>/dev/null; }

gates=${GATES:-2 3}
# Gate 2: the r7-direct workloads (rdma_campaign.py GPU_WORKLOADS, r7's bench settings).
for workload in "128 4000000 lz4" "32 10000000 lz4" "128 4000000 zstd"; do
  [[ " $gates " == *" 2 "* ]] || break
  read -r value records codec <<< "$workload"
  args="--records $records --value-bytes $value --compression $codec --l0-files 8 --block-bytes 4096 \
        --repetitions 4 --allow-fallocate false"
  rm -rf "$work/db"
  # shellcheck disable=SC2086
  numactl --physcpubind=24-27 --membind=1 "$bin/lsm_compaction_bench" --dir "$work/db" --modes native_cpu $args \
    > "$work/native.json" 2> "$work/native.err" || { cat "$work/native.err"; exit 1; }
  start_server 28 1 "$work/gate2.sock"
  before=$(cpu_of "$server")
  rm -rf "$work/db"
  # shellcheck disable=SC2086
  LSM_REMOTE_ENDPOINT=$endpoint numactl --physcpubind=24-27 --membind=1 "$bin/lsm_compaction_bench" \
    --dir "$work/db" --modes remote_merge $args > "$work/remote.json" 2> "$work/remote.err" \
    || { cat "$work/remote.err"; exit 1; }
  after=$(cpu_of "$server")
  stop_server
  python3 - "$work/native.json" "$work/remote.json" "$before" "$after" "$value" "$codec" "$work/server.out" <<'PY'
import json, sys
native = [json.loads(line) for line in open(sys.argv[1])]
remote = [json.loads(line) for line in open(sys.argv[2])]
gib = lambda runs: sum(r["input_bytes"] for r in runs) / 2**30
native_cpu = sum(r["rocksdb_cpu_seconds"] for r in native) / gib(native)
server_cpu = (float(sys.argv[4]) - float(sys.argv[3])) / gib(remote)
# The server's statistics line printed at exit: CPU of the threads inside the merge call.
stats = [json.loads(line) for line in open(sys.argv[7]) if line.startswith("{")][-1]
merge_cpu = stats.get("merge_thread_cpu_ns", 0) / 1e9 / gib(remote)
t = remote[-1].get("transform") or {}
print(json.dumps({"gate": 2, "value_bytes": int(sys.argv[5]), "codec": sys.argv[6],
                  "native_compaction_cpu_s_per_gib": native_cpu, "server_cpu_s_per_gib": server_cpu,
                  "ratio": server_cpu / native_cpu, "passes": server_cpu <= 1.15 * native_cpu,
                  "merge_thread_cpu_s_per_gib": merge_cpu, "merge_thread_ratio": merge_cpu / native_cpu,
                  "merge_thread_passes": merge_cpu <= 1.15 * native_cpu,
                  "remote_fallbacks": t.get("merge_fallbacks"), "remote_jobs": t.get("merge_jobs"),
                  "repetitions": len(remote)}))
PY
done

[[ " $gates " == *" 3 "* ]] || { rm -rf "$work"; exit 0; }
# Gate 3: replay recorded 128-byte LZ4 requests against K merges on K physical cores of node 1.
mkdir -p "$work/requests"
start_server 28 1 "$work/record.sock"
rm -rf "$work/db"
LSM_REMOTE_RECORD_DIR=$work/requests LSM_REMOTE_RECORD_LIMIT=64 LSM_REMOTE_ENDPOINT=$endpoint \
  numactl --physcpubind=24-27 --membind=1 "$bin/lsm_compaction_bench" --dir "$work/db" --modes remote_merge \
  --records 4000000 --value-bytes 128 --compression lz4 --l0-files 8 --block-bytes 4096 --subcompactions 8 \
  --allow-fallocate false > /dev/null 2> "$work/record.err" || { cat "$work/record.err"; exit 1; }
stop_server
echo "{\"gate\": 3, \"recorded_requests\": $(ls "$work/requests" | wc -l)}"
for repetition in 1 2 3; do
  for k in 1 4 8; do
    start_server "28-$((28 + k - 1))" "$k" "$work/gate3.sock"
    numactl --physcpubind=40-47 --membind=1 "$bin/lsm_rpc_bench" --endpoint "$endpoint" --replay "$work/requests" \
      --clients $((2 * k)) --duration 30 2> /dev/null \
      | python3 -c "import json,sys; r=json.loads(sys.stdin.readline()); r.update(gate=3, engines=$k, repetition=$repetition); print(json.dumps(r))"
    stop_server
  done
done
rm -rf "$work"
