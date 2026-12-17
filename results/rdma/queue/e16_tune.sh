#!/bin/bash
# E16 smoke test and phase 1 (PREREGISTRATION.md, "Equal cost with equal tuning at the GPU's
# capacity, E16"). Runs on malphite. Phase 2 (e16_main.sh) starts only after the chosen triggers
# are committed.
set -u
D=/tmp/sa29ali/drivers/rdma_campaign-e16.py
H=~/rdma-private/rdma-hosts-e16.json
OUT=/tmp/sa29ali/runs/e16; mkdir -p $OUT/smoke
S="LSM_RDMA_SERVER_BUDGET_MB=32768 LSM_RDMA_CACHE_MB=16384"; C=LSM_RDMA_CACHE_MB=4096
flags() { python3 -c "import json,sys; t=int(sys.argv[1]); print(json.dumps({'l0-trigger': t, 'max-bytes-for-level-base': t * 64 * 2**20, 'l0-slowdown': max(20, 2 * t), 'l0-stop': max(36, 3 * t)}))" "$1"; }
cd /tmp/sa29ali/drivers
md5sum $D /tmp/sa29ali/lsm-e16/build/e-cuda/lsm_compaction_server
ssh -o BatchMode=yes sa29ali@192.168.100.103 md5sum /tmp/sa29ali/lsm-e16/build/e-rdma/lsm_system_bench
echo "== smoke start $(date)"
python3 $D --experiment r9 --hosts $H --out $OUT/smoke --records 1000000 --counts 2 --native-counts 2 \
  --native8-counts 2 --policies fair --engines 4 --repetitions 1 --seed-base 3150 --warmup-seconds 5 \
  --duration-seconds 15 --gpu-telemetry --server-env "$S" --client-env "$C" --min-free-gb 3 \
  --extra-flags "$(flags 16)" --results-name e16-smoke.jsonl
echo "== smoke exit $? $(date)"
python3 /tmp/sa29ali/drivers/smoke_ok.py $OUT/smoke/e16-smoke.jsonl || { echo SMOKE-FAIL; exit 1; }
for T in 16 4 24 8; do
  echo "== tune T=$T start $(date)"
  python3 $D --experiment r9 --hosts $H --out $OUT --records 40000000 --counts 8 --native-counts 8 \
    --native8-counts 6 --policies fair --engines 4 --repetitions 1 --seed-base $((3199 + T)) \
    --warmup-seconds 30 --duration-seconds 120 --gpu-telemetry --server-env "$S" --client-env "$C" \
    --min-free-gb 3 --extra-flags "$(flags $T)" --results-name e16-tune-t$T.jsonl
  echo "== tune T=$T exit $? $(date)"
done
echo "== tuning done $(date)"
