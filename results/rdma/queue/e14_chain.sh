#!/bin/bash
# E14 (PREREGISTRATION.md, E14). Runs on malphite after E13.
set -u
D=/tmp/sa29ali/drivers/rdma_campaign-ef11cdb.py
OUT=/tmp/sa29ali/runs/e14; mkdir -p $OUT
S="LSM_RDMA_SERVER_BUDGET_MB=32768 LSM_RDMA_CACHE_MB=16384"; C=LSM_RDMA_CACHE_MB=4096
H=~/rdma-private/rdma-hosts-e.json
cd /tmp/sa29ali/drivers
md5sum $D /tmp/sa29ali/lsm-e/build/e-cuda/lsm_compaction_server /tmp/sa29ali/lsm-e/build/e-rdma/lsm_system_bench
E10="--records 20000000 --warmup-seconds 60 --duration-seconds 300 --db-scratch /tmp/sa29ali/e10 --wal --min-free-gb 15 --engines 4"
echo "== E14a closed start $(date)"
python3 $D --experiment r9 --hosts $H --out $OUT $E10 --counts 1,2 --native-counts 1,2 --policies "" \
  --arms service-fair-adaptive-cuts --l0-triggers 16 --seed-base 2899 --results-name e14a-closed.jsonl --server-env "$S" --client-env "$C"
echo "== E14a closed exit $? $(date)"
for NR in "1 382000" "2 366000"; do
  read -r N R <<< "$NR"
  echo "== E14a fixed N=$N rate=$R start $(date)"
  python3 $D --experiment r9 --hosts $H --out $OUT $E10 --counts $N --native-counts $N --policies "" \
    --arms service-fair-adaptive-cuts --rates $R --seed-base 2999 --results-name e14a-fixed.jsonl --server-env "$S" --client-env "$C"
  echo "== E14a fixed N=$N exit $? $(date)"
done
echo "== E14b memory start $(date)"
python3 $D --experiment r9 --hosts $H --out $OUT --counts 8 --native-counts 8 --policies fair --engines 4 --repetitions 3 \
  --seed-base 3099 --warmup-seconds 30 --duration-seconds 120 --gpu-telemetry --server-env "$S" --client-env "$C" \
  --results-name e14b-memory.jsonl
echo "== E14b exit $? $(date)"
echo "== E14 done $(date)"
