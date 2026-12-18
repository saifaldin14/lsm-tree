#!/bin/bash
# E9 (PREREGISTRATION.md, "Equal-cost RocksDB CPU pool over RDMA, E9", amendment of 2026-12-18).
# Runs on malphite after the gate rerun on pyke has passed and been recorded.
set -u
D=/tmp/sa29ali/drivers/rdma_campaign-e9b.py
H=~/rdma-private/rdma-hosts-e9b.json
OUT=/tmp/sa29ali/runs/e9; mkdir -p $OUT/smoke
S="LSM_RDMA_SERVER_BUDGET_MB=32768 LSM_RDMA_CACHE_MB=16384"; C=LSM_RDMA_CACHE_MB=4096
cd /tmp/sa29ali/drivers
md5sum $D /tmp/sa29ali/lsm-e16/build/e-cuda/lsm_compaction_server
ssh -o BatchMode=yes sa29ali@192.168.100.103 md5sum /tmp/sa29ali/lsm-e16/build/e-rdma/lsm_system_bench \
  /tmp/sa29ali/lsm-e16/build/e-rdma/lsm_compaction_server
echo "== smoke start $(date)"
python3 $D --experiment r11 --hosts $H --out $OUT/smoke --records 1000000 --instances 4 --engines 4 \
  --cpu-backend rocksdb_merge --cpu-host cpu_pool --pools "24-31" --seed-base 1850 --repetitions 1 \
  --warmup-seconds 5 --duration-seconds 15 --server-env "$S" --client-env "$C"
echo "== smoke exit $? $(date)"
python3 /tmp/sa29ali/drivers/smoke_ok.py $OUT/smoke/r11-cpu-pool.jsonl || { echo SMOKE-FAIL; exit 1; }
echo "== main start $(date)"
python3 $D --experiment r11 --hosts $H --out $OUT --instances 4 --engines 4 --cpu-backend rocksdb_merge \
  --cpu-host cpu_pool --pools "24-31;24-39;24-47" --seed-base 1899 --repetitions 3 \
  --warmup-seconds 30 --duration-seconds 120 --server-env "$S" --client-env "$C"
echo "== main exit $? $(date)"
