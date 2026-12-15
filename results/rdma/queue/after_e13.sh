#!/bin/bash
# Waits for E13, then E14, then rebuilds lsm-e9 (E9 amendment commit) and reruns E9 gates 2 and 3.
while tmux has-session -t e13 2>/dev/null; do sleep 60; done
/tmp/sa29ali/e14_chain.sh > /tmp/sa29ali/e14_chain.log 2>&1
bash /tmp/sa29ali/e9_rebuild.sh > /tmp/sa29ali/e9_rebuild.log 2>&1 || { echo REBUILD-FAIL; exit 1; }
P=sa29ali@192.168.100.103
ssh -o BatchMode=yes $P "mkdir -p /tmp/sa29ali/lsm-e9/build/e-rdma"
scp -q /tmp/sa29ali/lsm-e9/build/e-rdma/lsm_compaction_server /tmp/sa29ali/lsm-e9/build/e-rdma/lsm_compaction_bench /tmp/sa29ali/lsm-e9/build/e-rdma/lsm_rpc_bench /tmp/sa29ali/lsm-e9/build/e-rdma/lsm_system_bench /tmp/sa29ali/lsm-e9/results/rdma/e9_gates.sh $P:/tmp/sa29ali/lsm-e9/build/e-rdma/
ssh -o BatchMode=yes $P "md5sum /tmp/sa29ali/lsm-e9/build/e-rdma/*; GATES=\"2 3\" bash /tmp/sa29ali/lsm-e9/build/e-rdma/e9_gates.sh /tmp/sa29ali/lsm-e9/build/e-rdma /dev/shm/sa29ali/e9gate" > /tmp/sa29ali/e9_gates3.out 2> /tmp/sa29ali/e9_gates3.err
echo AFTER-E13-DONE
