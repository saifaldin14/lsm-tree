#!/bin/bash
# E17 (PREREGISTRATION.md, "Reads under a large level 0, E17"). Runs on malphite after E16's main phase.
set -u
while tmux has-session -t e16main 2>/dev/null; do sleep 60; done
D=/tmp/sa29ali/drivers/rdma_campaign-e16.py
H=~/rdma-private/rdma-hosts-e16.json
OUT=/tmp/sa29ali/runs/e17; mkdir -p $OUT/smoke
S="LSM_RDMA_SERVER_BUDGET_MB=32768 LSM_RDMA_CACHE_MB=16384"; C=LSM_RDMA_CACHE_MB=4096
flags() {  # $1 read percent, $2 trigger
  python3 -c "import json,sys; r,t=int(sys.argv[1]),int(sys.argv[2]); print(json.dumps({'read-percent': r, 'distribution': 'uniform', 'threads': 4, 'batch-size': 1, 'background-jobs': 2, 'subcompactions': 4, 'adaptive-yield': True, 'l0-trigger': t, 'max-bytes-for-level-base': t * 64 * 2**20, 'l0-slowdown': max(20, 2 * t), 'l0-stop': max(36, 3 * t)}))" "$1" "$2"
}
cd /tmp/sa29ali/drivers
md5sum $D /tmp/sa29ali/lsm-e16/build/e-cuda/lsm_compaction_server
echo "== smoke start $(date)"
python3 $D --experiment r9 --hosts $H --out $OUT/smoke --records 1000000 --counts 2 --native-counts 2 \
  --policies fair --engines 4 --repetitions 1 --seed-base 3450 --warmup-seconds 5 --duration-seconds 15 \
  --gpu-telemetry --server-env "$S" --client-env "$C" --min-free-gb 3 --extra-flags "$(flags 50 4)" \
  --results-name e17-smoke.jsonl
echo "== smoke exit $? $(date)"
python3 /tmp/sa29ali/drivers/smoke_ok.py $OUT/smoke/e17-smoke.jsonl || { echo SMOKE-FAIL; exit 1; }
CELLS=(a:50:4 a:50:8 a:50:24 b:95:4 b:95:8 b:95:24)
for B in 1 2 3; do
  ORDER=$(python3 -c "import random,sys; i=list(range(6)); random.Random(3500+int(sys.argv[1])).shuffle(i); print(' '.join(map(str,i)))" $B)
  for I in $ORDER; do
    IFS=: read W R T <<< "${CELLS[$I]}"
    echo "== E17 block $B $W T=$T start $(date)"
    python3 $D --experiment r9 --hosts $H --out $OUT --records 40000000 --counts 8 --native-counts 8 \
      --policies fair --engines 4 --repetitions 1 --seed-base $((3499 + 10 * B + I)) \
      --warmup-seconds 30 --duration-seconds 120 --gpu-telemetry --server-env "$S" --client-env "$C" \
      --min-free-gb 3 --extra-flags "$(flags $R $T)" --results-name e17-$W-t$T-b$B.jsonl
    echo "== E17 block $B $W T=$T exit $? $(date)"
  done
done
echo "== E17 done $(date)"
