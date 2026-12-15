#!/bin/bash
# After E13, E14 and the E9 gates (after_e13.sh): E9, E15, E3, each with an automatically checked
# smoke test (not reported) before its reported runs. Runs on malphite.
set -u
D=/tmp/sa29ali/drivers/rdma_campaign-91ee0de.py
S="LSM_RDMA_SERVER_BUDGET_MB=32768 LSM_RDMA_CACHE_MB=16384"; C=LSM_RDMA_CACHE_MB=4096
H=~/rdma-private
cd /tmp/sa29ali/drivers
while tmux has-session -t after 2>/dev/null; do sleep 60; done
md5sum $D
echo "== gates $(date)"; cat /tmp/sa29ali/after_e13.log
if python3 /tmp/sa29ali/gates_ok.py /tmp/sa29ali/e9_gates3.out; then
  echo "== E9 smoke $(date)"
  python3 $D --experiment r11 --hosts $H/rdma-hosts-e9.json --out /tmp/sa29ali/runs/e9-smoke --records 1000000 \
    --instances 4 --engines 4 --cpu-backend rocksdb_merge --cpu-host cpu_pool --pools "24-31;24-39;24-47" \
    --seed-base 1899 --repetitions 1 --warmup-seconds 5 --duration-seconds 20 --server-env "$S" --client-env "$C"
  if python3 /tmp/sa29ali/smoke_ok.py /tmp/sa29ali/runs/e9-smoke/r11-cpu-pool.jsonl; then
    echo "== E9 start $(date)"
    python3 $D --experiment r11 --hosts $H/rdma-hosts-e9.json --out /tmp/sa29ali/runs/e9 \
      --instances 4 --engines 4 --cpu-backend rocksdb_merge --cpu-host cpu_pool --pools "24-31;24-39;24-47" \
      --seed-base 1899 --repetitions 3 --server-env "$S" --client-env "$C"
    echo "== E9 exit $? $(date)"
  else echo "== E9 smoke FAILED, E9 not run"; fi
else echo "== E9 gates FAILED, E9 not run"; fi
echo "== E15 smoke $(date)"
for phase in sharing isolation; do
  python3 $D --experiment r12 --hosts $H/rdma-hosts-e15.json --out /tmp/sa29ali/runs/e15-smoke --records 1000000 \
    --phase $phase --repetitions 1 --seed-base 3199 --warmup-seconds 5 --duration-seconds 20 \
    --server-env "$S" --client-env "$C" --results-name $phase.jsonl
done
if python3 /tmp/sa29ali/smoke_ok.py /tmp/sa29ali/runs/e15-smoke/sharing.jsonl /tmp/sa29ali/runs/e15-smoke/isolation.jsonl; then
  echo "== E15a start $(date)"
  python3 $D --experiment r12 --hosts $H/rdma-hosts-e15.json --out /tmp/sa29ali/runs/e15 --phase sharing --repetitions 3 \
    --seed-base 3199 --server-env "$S" --client-env "$C" --results-name e15a-sharing.jsonl
  echo "== E15a exit $? $(date)"
  echo "== E15b start $(date)"
  python3 $D --experiment r12 --hosts $H/rdma-hosts-e15.json --out /tmp/sa29ali/runs/e15 --phase isolation --repetitions 3 \
    --seed-base 3299 --server-env "$S" --client-env "$C" --results-name e15b-isolation.jsonl
  echo "== E15b exit $? $(date)"
else echo "== E15 smoke FAILED, E15 not run"; fi
E3=(--hosts $H/rdma-hosts-e.json --counts 1 --native-counts 1 --policies fair --engines 4 --db-scratch /tmp/sa29ali/e3
    --golden-scratch /dev/shm/sa29ali/e3 --min-free-gb 15 --server-env "$S" --client-env "$C")
W='{"use-direct-io": true}'
Y='{"use-direct-io": true, "batch-size": 1, "read-percent": 50, "distribution": "uniform", "threads": 4, "background-jobs": 2, "adaptive-yield": true}'
echo "== E3 smoke $(date)"
python3 $D --experiment r9 "${E3[@]}" --out /tmp/sa29ali/runs/e3-smoke --records 1000000 --repetitions 1 --seed-base 3399 \
  --warmup-seconds 5 --duration-seconds 20 --extra-flags "$W" --results-name write.jsonl
python3 $D --experiment r9 "${E3[@]}" --out /tmp/sa29ali/runs/e3-smoke --records 1000000 --repetitions 1 --seed-base 3499 \
  --warmup-seconds 5 --duration-seconds 20 --extra-flags "$Y" --results-name ycsb.jsonl
if python3 /tmp/sa29ali/smoke_ok.py /tmp/sa29ali/runs/e3-smoke/write.jsonl /tmp/sa29ali/runs/e3-smoke/ycsb.jsonl; then
  echo "== E3 write start $(date)"
  python3 $D --experiment r9 "${E3[@]}" --out /tmp/sa29ali/runs/e3 --records 100000000 --repetitions 3 --seed-base 3399 \
    --warmup-seconds 60 --duration-seconds 300 --extra-flags "$W" --results-name e3-write.jsonl
  echo "== E3 write exit $? $(date)"
  echo "== E3 ycsb start $(date)"
  python3 $D --experiment r9 "${E3[@]}" --out /tmp/sa29ali/runs/e3 --records 100000000 --repetitions 3 --seed-base 3499 \
    --warmup-seconds 60 --duration-seconds 300 --extra-flags "$Y" --results-name e3-ycsb.jsonl
  echo "== E3 ycsb exit $? $(date)"
else echo "== E3 smoke FAILED, E3 not run"; fi
ssh -o BatchMode=yes sa29ali@192.168.100.103 "rm -rf /tmp/sa29ali/e3/r9; df -h / | tail -1"
echo "== overnight done $(date)"
