#!/usr/bin/env bash
# Drain section of tests/remote_compaction_test.sh, keeping logs (debugging only).
set -uo pipefail
server=$1; bench=$2; backend=$3; work=$4
rm -rf "$work"; mkdir -p "$work"
prefix=tcp://127.0.0.1
start_server() {
  "$server" --listen "$prefix:0" --backend "$backend" "${@:2}" > "$work/$1.out" 2> "$work/$1.err" &
  eval "$1_pid=$!"
  for _ in $(seq 1 100); do grep -q '^listening ' "$work/$1.out" 2>/dev/null && break; sleep 0.1; done
  eval "$1_endpoint=\$(awk '/^listening /{print \$2; exit}' \"\$work/$1.out\")"
}
start_server drain_a --drain-seconds 20
start_server drain_b --engines 2 --scheduler fair
sed -n '/cat > "\$work\/forward.py" <<.PY./,/^PY$/p' tests/remote_compaction_test.sh | sed '1d;$d' > "$work/forward.py"
python3 "$work/forward.py" "$drain_a_endpoint" "$drain_b_endpoint" "$drain_a_pid" > "$work/forward.out" 2> "$work/forward.err" &
forward=$!
for _ in $(seq 1 100); do grep -q '^listening ' "$work/forward.out" 2>/dev/null && break; sleep 0.1; done
LSM_REMOTE_ENDPOINT=$(awk '/^listening /{print $2; exit}' "$work/forward.out") "$bench" --dir "$work/db" \
    --modes native_cpu,remote_merge --records 50000 --l0-files 4 --target-file-bytes 1048576 --delete-fraction 0.05 \
    --subcompactions 4 > "$work/run.json" 2> "$work/run.err"
rc=$?
wait "$drain_a_pid" 2>/dev/null
kill "$forward" "$drain_b_pid" 2>/dev/null; wait 2>/dev/null
echo "rc=$rc $(cat $work/run.err)"
