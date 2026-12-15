#!/bin/bash
# E13 (PREREGISTRATION.md, "Native RocksDB at equal cost, E13"). Runs on malphite.
set -u
D=/tmp/sa29ali/drivers/rdma_campaign-ef11cdb.py
OUT=/tmp/sa29ali/runs/e13; mkdir -p $OUT
S="LSM_RDMA_SERVER_BUDGET_MB=32768 LSM_RDMA_CACHE_MB=16384"; C=LSM_RDMA_CACHE_MB=4096
cd /tmp/sa29ali/drivers
md5sum $D ~/lsm-tree/build/zyra-cuda/lsm_compaction_server ~/lsm-tree/build/zyra-rdma/lsm_system_bench /tmp/sa29ali/lsm-e/build/e-cuda/lsm_compaction_server /tmp/sa29ali/lsm-e/build/e-rdma/lsm_system_bench
echo "== E13a start $(date)"
python3 $D --experiment r9 --hosts ~/rdma-private/rdma-hosts-m5n8.json --out $OUT --counts 4,6 --native-counts 4,6 \
  --native8-counts 4,6 --policies fair --engines 4 --repetitions 3 --seed-base 2599 --warmup-seconds 30 --duration-seconds 120 \
  --gpu-telemetry --server-env "$S" --client-env "$C" --results-name e13a-closed.jsonl
echo "== E13a exit $? $(date)"
echo "== E13b start $(date)"
python3 $D --experiment r9 --hosts ~/rdma-private/rdma-hosts-m5n8.json --out $OUT --counts 6 --native-counts 6 \
  --native8-counts 6 --policies fair --engines 4 --repetitions 3 --seed-base 2699 --warmup-seconds 60 --duration-seconds 180 \
  --rates 200000,280000,360000 --service-only-rates 560000 --server-env "$S" --client-env "$C" --results-name e13b-fixed.jsonl
echo "== E13b exit $? $(date)"
echo "== E13c start $(date)"
python3 $D --experiment r9 --hosts ~/rdma-private/rdma-hosts-e8.json --out $OUT --records 20000000 --counts 4 --native-counts 4 \
  --native8-counts 4 --policies "" --arms service-fair-adaptive-cuts --engines 4 --repetitions 3 --seed-base 2799 \
  --warmup-seconds 60 --duration-seconds 300 --db-scratch /tmp/sa29ali/e10 --wal --min-free-gb 15 \
  --server-env "$S" --client-env "$C" --results-name e13c-durable.jsonl
echo "== E13c exit $? $(date)"
echo "== chain done $(date)"
