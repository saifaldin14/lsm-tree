#!/bin/bash
# E19 (PREREGISTRATION.md, "Large databases sharing one GPU, E19"). Runs on malphite.
set -u
D=/tmp/sa29ali/drivers/rdma_campaign-e19.py
H=~/rdma-private/rdma-hosts-e19.json
OUT=/tmp/sa29ali/runs/e19; mkdir -p $OUT/smoke
S="LSM_RDMA_SERVER_BUDGET_MB=32768 LSM_RDMA_CACHE_MB=16384"
C="LSM_REMOTE_CONNECTIONS=16 LSM_RDMA_CACHE_MB=16384"
F='{"service-fair": {"threads": 32, "subcompactions": 4, "pipelined-write": true, "adaptive-yield": false, "background-jobs": 16}}'
cd /tmp/sa29ali/drivers
md5sum $D /tmp/sa29ali/lsm-e16/build/e-cuda/lsm_compaction_server
echo "== smoke start $(date)"
python3 $D --experiment r9 --hosts $H --out $OUT/smoke --records 1000000 --counts 1 --native-counts none \
  --wide-counts "16:1;32:1" --service-slots db_slots_16 --policies fair --engines 4 --repetitions 1 \
  --seed-base 3550 --warmup-seconds 5 --duration-seconds 15 --gpu-telemetry --server-env "$S" --client-env "$C" \
  --min-free-gb 3 --design-flags "$F" --results-name e19-smoke.jsonl
echo "== smoke exit $? $(date)"
python3 /tmp/sa29ali/drivers/smoke_ok.py $OUT/smoke/e19-smoke.jsonl || { echo SMOKE-FAIL; exit 1; }
echo "== main start $(date)"
python3 $D --experiment r9 --hosts $H --out $OUT --records 50000000 --counts 1,2,3 --native-counts none \
  --wide-counts "16:2,3;32:1" --service-slots db_slots_16 --policies fair --engines 4 --repetitions 3 \
  --seed-base 3600 --warmup-seconds 30 --duration-seconds 120 --gpu-telemetry --server-env "$S" --client-env "$C" \
  --min-free-gb 3 --design-flags "$F" --results-name e19-main.jsonl
echo "== main exit $? $(date)"
