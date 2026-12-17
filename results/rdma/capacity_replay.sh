#!/usr/bin/env bash
# Exploratory capacity benchmark (not reported): replay recorded requests against the worker on
# malphite over unix://. Usage: cap.sh BUILD_DIR LABEL "K list" [extra server env]
set -u
B=$1; L=$2; KS=$3; EXTRA=${4:-}
W=/dev/shm/sa29ali/cap; mkdir -p $W
ENV="LSM_DISABLE_GPU_INPUT=1 LSM_CUDA_SYNC=blocking LSM_GPU_OUTPUT_MIN_BLOCK_BYTES=1024 LSM_MERGE_READ_THREADS=4 LSM_GPU_PINNED_PREALLOC_MB=1024 LSM_RDMA_SERVER_BUDGET_MB=32768 LSM_RDMA_CACHE_MB=16384"
for K in $KS; do
  rm -f $W/s.sock $W/s.out
  env $ENV $EXTRA numactl --physcpubind=0-3 --membind=0 $B/lsm_compaction_server --listen unix://$W/s.sock --backend cuda_merge --engines $K --scheduler fair > $W/s.out 2> $W/s.err &
  SP=$!
  for _ in $(seq 1 1200); do grep -q '^listening ' $W/s.out 2>/dev/null && break; sleep 0.1; done
  EP=$(awk '/^listening /{print $2; exit}' $W/s.out)
  T0=$(awk '{print $14+$15}' /proc/$SP/stat)
  numactl --physcpubind=4-19 --membind=0 $B/lsm_rpc_bench --endpoint $EP --replay /dev/shm/sa29ali/req --clients ${CLIENTS:-16} --duration 60 > $W/r.json 2> $W/r.err
  T1=$(awk '{print $14+$15}' /proc/$SP/stat)
  kill $SP; wait $SP 2>/dev/null
  python3 - "$W/r.json" "$L" "$K" "$T0" "$T1" "$W/s.out" <<'PY'
import json, sys
r = json.loads(open(sys.argv[1]).readline())
stats = [json.loads(l) for l in open(sys.argv[6]) if l.startswith("{")]
s = stats[-1] if stats else {}
cpu = (float(sys.argv[5]) - float(sys.argv[4])) / 100 / r.get("seconds", 60)
print(json.dumps({"label": sys.argv[2], "engines": int(sys.argv[3]), "gib_s": round(r["input_gib_per_second"], 3),
                  "jobs": r["jobs"], "failures": r["failures"], "p50_s": r["latency_p50_s"], "p99_s": r["latency_p99_s"],
                  "server_cores": round(cpu, 2), "oom_retries": s.get("merge_oom_retries"),
                  "fallbacks": s.get("merge_fallbacks")}))
PY
done
