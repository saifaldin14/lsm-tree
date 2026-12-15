#!/bin/bash
# Rebuilds /tmp/sa29ali/lsm-e9 (sources at the E9 amendment commit, SOURCE_COMMIT) for E9.
set -eu
cd /tmp/sa29ali/lsm-e9
cat SOURCE_COMMIT
cmake --build build/e-cuda -j 12 --target lsm_compaction_server lsm_compaction_bench lsm_system_bench lsm_block_tests > /tmp/sa29ali/e9_rebuild_cuda.log 2>&1
cmake --build build/e-rdma -j 12 --target lsm_compaction_server lsm_compaction_bench lsm_rpc_bench lsm_system_bench > /tmp/sa29ali/e9_rebuild_rdma.log 2>&1
(cd build/e-cuda && ctest -R "rocksdb_merge|blocks" > /tmp/sa29ali/e9_rebuild_ctest.log 2>&1; echo "ctest rc $?")
md5sum build/e-cuda/lsm_compaction_server build/e-rdma/lsm_compaction_server build/e-rdma/lsm_system_bench build/e-rdma/lsm_compaction_bench
echo REBUILD-OK
