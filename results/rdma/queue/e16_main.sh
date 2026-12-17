#!/bin/bash
# E16 phase 2 (PREREGISTRATION.md, E16). Runs on malphite after the chosen triggers are committed.
# Usage: e16_main.sh T_SERVICE T_NATIVE4 T_NATIVE8
set -u
D=/tmp/sa29ali/drivers/rdma_campaign-e16.py
H=~/rdma-private/rdma-hosts-e16.json
OUT=/tmp/sa29ali/runs/e16
S="LSM_RDMA_SERVER_BUDGET_MB=32768 LSM_RDMA_CACHE_MB=16384"; C=LSM_RDMA_CACHE_MB=4096
DESIGN_FLAGS=$(python3 -c "
import json, sys
def f(t):
    t = int(t)
    return {'l0-trigger': t, 'max-bytes-for-level-base': t * 64 * 2**20, 'l0-slowdown': max(20, 2 * t), 'l0-stop': max(36, 3 * t)}
print(json.dumps({'service-fair': f(sys.argv[1]), 'native': f(sys.argv[2]), 'native-8core': f(sys.argv[3])}))" "$1" "$2" "$3")
echo "design flags: $DESIGN_FLAGS"
cd /tmp/sa29ali/drivers
md5sum $D /tmp/sa29ali/lsm-e16/build/e-cuda/lsm_compaction_server
echo "== main start $(date)"
python3 $D --experiment r9 --hosts $H --out $OUT --records 40000000 --counts 6,8,10 --native-counts 8,10 \
  --native8-counts 6 --policies fair --engines 4 --repetitions 3 --seed-base 3300 \
  --warmup-seconds 30 --duration-seconds 120 --gpu-telemetry --server-env "$S" --client-env "$C" \
  --min-free-gb 3 --design-flags "$DESIGN_FLAGS" --results-name e16-main.jsonl
echo "== main exit $? $(date)"
