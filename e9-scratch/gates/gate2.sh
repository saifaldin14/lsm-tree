#!/usr/bin/env bash
# E9 gate 2: server CPU per GiB (rocksdb_merge or cpu_merge) vs native compaction CPU per GiB,
# one r7-direct workload, server and client on pyke over unix://.
# Usage: gate2.sh BACKEND VALUE_BYTES RECORDS CODEC OUT_DIR
set -euo pipefail
root=/tmp/sa29ali/lsm-e9
B=$root/build/e9-rdma
backend=$1 value=$2 records=$3 codec=$4 out=$5
work=$root/g2
mkdir -p "$work" "$out"
rm -rf "$work/db" "$work/s.sock" "$work/ctl"
mkfifo "$work/ctl"
# r7's environment (results/rdma/rdma_campaign.py GPU_ENV), for server and client.
ENVS="LSM_DISABLE_GPU_INPUT=1 LSM_CUDA_SYNC=blocking LSM_GPU_OUTPUT_MIN_BLOCK_BYTES=1024 LSM_MERGE_READ_THREADS=4 LSM_GPU_MERGE_STREAMS=2"
env $ENVS numactl --physcpubind=24-47 --membind=1 "$B/lsm_compaction_server" --listen "unix://$work/s.sock" \
  --backend "$backend" > "$out/server.out" 2> "$out/server.err" &
spid=$!
for _ in $(seq 1 100); do grep -q '^listening ' "$out/server.out" 2>/dev/null && break; sleep 0.1; done
tck=$(getconf CLK_TCK)
cpu() { awk -v t="$tck" '{printf "%.2f", ($14+$15)/t}' /proc/$spid/stat; }
# The bench writes enable/disable to LSM_PERF_CTL right around the measured CompactRange.
( while true; do while read -r cmd; do echo "$cmd $(date +%s.%N) $(cpu)"; done < "$work/ctl"; done ) > "$out/ctl.log" &
reader=$!
idle0=$(cpu); sleep 5; idle1=$(cpu)
echo "idle_server_cpu_5s $idle0 $idle1" > "$out/idle.txt"
env $ENVS LSM_PERF_CTL="$work/ctl" LSM_REMOTE_ENDPOINT="unix://$work/s.sock" numactl --physcpubind=0-23 --membind=0 \
  "$B/lsm_compaction_bench" --modes native_cpu,remote_merge --dir "$work/db" --records "$records" --value-bytes "$value" \
  --compression "$codec" --l0-files 8 --block-bytes 4096 --repetitions 4 --allow-fallocate false \
  > "$out/bench.jsonl" 2> "$out/bench.err" || echo "bench exit $?" >> "$out/bench.err"
kill "$reader" 2>/dev/null || true
kill -INT "$spid"; wait "$spid" || true
rm -rf "$work"
