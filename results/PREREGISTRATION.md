# Preregistration: GPU compaction offload campaigns

Written before the full campaigns run. Changes after data collection are
listed at the end with their reasons.

## Systems compared

| Name | Mode | Description |
|---|---|---|
| Native | `native_cpu` | RocksDB 11.8, hardware CRC32C, no offload |
| Compression only | `gpu_output` | GPU LZ4 + CRC32C of output blocks (LZ4 configurations only) |
| Merge | `cuda_merge` + `LSM_DISABLE_GPU_BUILD=1` | GPU merge, CPU block building |
| Full offload | `cuda_merge` | GPU merge and block building |

All runs use `LSM_DISABLE_GPU_INPUT=1 LSM_CUDA_SYNC=blocking
LSM_GPU_OUTPUT_MIN_BLOCK_BYTES=1024 LSM_MERGE_READ_THREADS=4
LSM_GPU_MERGE_STREAMS=2`. Every design is run at 2 and 4 background jobs
(more for larger core budgets). Each is reported at its best setting, and
all settings are kept in the data.

## Hypotheses

- **H1 (isolated compaction):** full offload reduces CPU time per GiB
  compacted by at least 2× against native, for every value size and codec.
- **H2 (compaction-bound database):** with batched writes on 4 cores, full
  offload raises ingest-and-compact throughput by at least 1.3× and lowers
  p99 write latency, against native at its best background-job setting.
- **H3 (equal cost):** native RocksDB needs at least twice as many cores as
  full offload to match full offload's ingest-and-compact throughput on
  batched writes.
- **H4 (no harm):** on read-heavy workloads (YCSB B), full offload's
  throughput and p99 read latency are within 5% of native's.
- **H5 (boundary):** on the SATA SSD, gains shrink once compaction becomes
  I/O-bound. We report where.
- **H6 (read trade-off):** at equal CPU, aggressive compaction settings with
  full offload give lower p99 read latency than native's default settings.
- **H7 (sharing):** one GPU serving 4 database instances keeps at least 80% of
  the single-instance per-instance gain.

## Primary metrics

- **Ingest-and-compact throughput:** operations divided by the time from the
  first operation to the end of catch-up compaction.
- **CPU time per operation:** whole process, over the same interval.
- **Tail latency:** p99 write latency, and p99 read latency where reads
  exist, during the measurement window.
- **Energy per operation:** RAPL package + DRAM plus GPU board power over the
  same interval, absolute and minus idle power.
- **Isolated compaction:** throughput in MiB of input per second and CPU
  seconds per GiB of input.

Secondary metrics: write amplification, stall fraction, compaction CPU
share, GPU fallbacks.

## Design and analysis

- **Repetitions:** in randomized order within blocks; the grids are in
  `configs/system/`.

  | Campaign | Grid | Repetitions | Seed |
  |---|---|---|---|
  | Main | `main.json` | 5 | 101 |
  | Equal cost | `equal-cost.json` (4-core points come from Main) | 5 | 102 |
  | YCSB | `ycsb.json` | 3 | 103 |
  | Contention | `contention.json` (4 cores without background load come from Main) | 3 | 104 |
  | Read trade-off | `read-tradeoff.json` | 3 | 105 |
  | Shared GPU | `shared-gpu.json` | 3 | 106 |
  | SSD scale | `ssd-scale.json` (200 M keys) | 3 | 107 |
  | Isolated compaction | `compaction_sweep.sh` | 3 warm runs | n/a |
- **Pilot:** a short run of every driver feature (merge-only design,
  background load, shared GPU, multi-node core budgets, YCSB mixes) checked
  for failures before the campaigns; pilot data is discarded.
- **Statistics:** medians with 95% percentile-bootstrap confidence
  intervals (10,000 resamples). Ratios against native are computed per
  repetition block (paired) and bootstrapped. A hypothesis holds if the
  95% CI of the paired ratio lies entirely beyond the stated threshold.
- **Exclusions:** a trial is excluded only if:
  - it fails verification, exits non-zero, or the GPU path falls back for
    more than 1% of jobs (all reported); or
  - other users' processes used more than 5% of host CPU during it (recorded
    per trial); such trials are re-run at the end of the campaign.
- **Fixed settings:** 50 M keys and 128-byte values on /dev/shm; 200 M keys
  on the SSD. Each run has 30 s of warm-up, then 120 s of measurement
  (/dev/shm) or 1,800 s (SSD scale runs).

## Comparison with earlier designs (added before these runs)

Earlier GPU and FPGA compaction systems run on other stores (LevelDB, X-Engine,
key-value-separated stores), so their published speedups are not comparable
with ours. We rebuild each design inside our system. Each rebuild uses our GPU
code for the steps that design offloads, and RocksDB's own CPU code for every
step it does not. Every rebuild passes the same exact differential check as
native RocksDB.

| Name | Stands in for | Settings | GPU | CPU (RocksDB code) |
|---|---|---|---|---|
| Sort/merge offload (`sort_merge`) | gLSM, gParaKV | `cuda_merge` + `LSM_DISABLE_GPU_BUILD=1 LSM_GPU_CPU_DECOMPRESS=1 LSM_DISABLE_GPU_OUTPUT=1` | unpack, sort, merge, drop hidden versions | checksum check and decompression of input; `CompactionIterator`; block building, compression and checksums |
| Pipeline offload without compression (`pipeline_no_compression`) | LUDA, MSST'24, FPGA (FAST'20) | `cuda_merge` + `LSM_GPU_CPU_DECOMPRESS=1 LSM_GPU_CPU_COMPRESS=1` | unpack, sort, merge, deletions, block building, filter hashes | checksum check and decompression of input; compression and checksum of output |

Fairness rules:

- **Checksums follow compression.** RocksDB checksums a block after
  compressing it, so wherever compression stays on the CPU, its checksum does
  too. Compactions whose input has no compressed block keep input checksums on
  the GPU. With no compression, the pipeline rebuild is therefore identical to
  full offload.
- **Generous to the earlier designs.**
  - Input decompression in the rebuilds runs on the 4 parallel read threads.
  - LUDA's CPU-assisted sort is replaced by our GPU sort.
- **Not reproduced:**
  - MSST'24's direct SSD-to-GPU transfers, which cannot help on /dev/shm.
  - gLSM/gParaKV's separate value storage, which our GPU path does not
    support. This is covered by running gParaKV's own code (H12).

Hypotheses:

- **H8 (no compression):** with no compression, the pipeline rebuild's
  isolated compaction time is within 15% of full offload's.
- **H9 (isolated, compressed):** with LZ4 and with ZSTD, full offload uses less
  CPU per GiB than the pipeline rebuild, which uses less than the sort/merge
  rebuild. The gap between full offload and the pipeline rebuild is larger
  for ZSTD than for LZ4.
- **H10 (database, compressed):** with batched writes on 4 cores and LZ4, full
  offload's paired throughput ratio against native exceeds every rebuild's.
  The pipeline rebuild's gain over native (ratio − 1) is less than half of
  full offload's.
- **H11 (equal cost):** on 8 cores with batched LZ4 writes, the pipeline
  rebuild's throughput is below native's on 32 cores, while full offload's is
  not.
- **H12 (gParaKV, descriptive):** all systems run under gParaKV's own YCSB
  driver, on the same 4 cores and GPU with data on tmpfs (gParaKV's
  persistent-memory pool is emulated in DRAM). The systems are gParaKV,
  native RocksDB, RocksDB with BlobDB (its own key/value separation) and full
  offload. Block compression is off, as in gParaKV's driver; native and full
  offload are also run with LZ4. Each run loads the records with one client,
  then runs YCSB A (Zipfian), with 128-byte and 1-KiB values. We report load
  and YCSB A throughput and CPU time, with no directional hypothesis.

Runs:

| Campaign | Grid / script | Repetitions | Seed |
|---|---|---|---|
| Isolated, earlier designs | `prior_compaction_sweep.sh` (same workloads as the isolated sweep) | 3 warm runs | n/a |
| Database, LZ4 | `prior-lz4.json` (golden `golden-50m`) | 5 | 111 |
| Database, ZSTD | `prior-zstd.json` (golden built with `--compression zstd`) | 3 | 112 |
| Database, no compression | `prior-none.json` (golden built with `--compression none`) | 3 | 113 |
| Equal cost, earlier designs | `prior-equal-cost.json` | 5 | 114 |
| gParaKV head-to-head | `gparakv/setup.sh`, `gparakv/run.sh` | 3 | fixed per repetition |

Analysis, statistics and exclusions are as above. Native and full offload are
re-run inside these campaigns so that every ratio is paired within a block.

### Earlier designs with tuned settings (added 2026-11-10, before these runs)

The whole-database comparison above ran every design with 1 subcompaction and 2 or 4
background jobs. AUDIT item 16 shows that this caps native RocksDB. It is re-run with tuned
settings, for the strongest earlier design only: the pipeline rebuild, which was best in
every compressed workload.

- **Arms, 4 cores, batched writes:**
  - Native and full offload use their registered 4-core settings from `v3-headline.json`.
  - The pipeline rebuild is run twice, with native's settings and with full offload's.
    The better of the two (higher median throughput) is reported, giving the earlier
    design the benefit of the doubt.
- **Run:** 50 M records, 120 s warm-up plus 300 s, verification on, memory preferred on
  node 0, 3 blocks, schedule seed 7.
  - LZ4 uses golden `golden-50m`.
  - ZSTD uses a golden built with `--compression zstd`.
- **Reported:** throughput, ingest-plus-compaction throughput and CPU per write, each with
  95% bootstrap CIs, for full offload against the better pipeline arm and against native.
- **Hypothesis H8b:** with tuned settings, full offload's throughput and its CPU per write
  are both better than the better pipeline arm's, with the 95% CI excluding 1, for LZ4
  and for ZSTD. Whatever the outcome, these runs replace the untuned numbers in the README.
- **Outcome, LZ4 (2026-11-10, `data/prior-tuned/lz4`, 3 blocks, all verified): supported.**
  Full offload 756k writes/s and 4.28 µs CPU per write; better pipeline arm (full
  offload's flags) 592k and 6.69 µs: 1.28× throughput (CI 1.27 to 1.28), 1.56× less CPU
  (CI 1.55 to 1.57). Pipeline with native's flags 523k; native 498k. ZSTD paused for the
  MPS quick pass and resumes after it.

### Shared GPU with MPS, tuned (added 2026-11-10, before these runs)

The cost of a dedicated GPU is not repaid at 4 to 8 cores. One database uses a small share
of the GPU, so the GPU's cost per database falls if several share it. The earlier
shared-GPU campaign (untuned native, no MPS) kept 95% of ours' single-database throughput
with 2 databases and 69% with 4, and its total GPU throughput stopped growing at 4. Each
database process has its own CUDA context, so the GPU time-slices between them. CUDA MPS
runs all processes through one server so their kernels can overlap.

- **Run** (`shared_mps.sh`, zyra, after the tuned earlier-design campaign ends):
  - CUDA MPS daemon started as the user for the GPU arms only, and stopped afterwards.
  - Databases per GPU N in {1, 2, 4}, at 4 and at 8 cores per database. Each database
    has its own cores and its own copy of `golden-50m`.
  - Native and full offload use their registered `v3-headline.json` settings for that
    core count, with the same N.
  - 30 s warm-up plus 120 s, as the registered shared-GPU campaign; verification on;
    2 blocks, schedule seed 108.
- **Reported:** per-database ingest-plus-compaction throughput, the share of ours'
  N=1 throughput each database keeps, GPU utilisation, CPU fallbacks, and cost per
  write with the GPU priced at `prices.json` divided by N.
- **Parity thresholds**, computed before the runs by `cost_model.py` from the tuned runs
  and `prices.json`: ours' per-database cost matches native's when each database keeps
  at least 92% (4 cores, N=4), 96% (8 cores, N=2) or 81% (8 cores, N=4) of its N=1
  throughput.
- **Hypothesis H7b:** at 8 cores with N=4, each database keeps at least 81%. No other
  outcome is predicted; every N and core count is reported.
- **Also run, after MPS is stopped:** native RocksDB on 32 cores with its registered
  tuned settings and the X3 protocol (120 s plus 300 s, 3 blocks, seed 109), replacing
  the 60 s tuning trial in the cost figure.
- **Order changed before any data (10:58):** to report sooner, a quick pass runs first: one
  block (seed 108) of full offload at 8 cores with N in {1, 2, 4}, at 4 cores with N in
  {1, 4}, and native at N=1 for 4 and 8 cores. Then the 32-core run, then the full grid
  above. The quick pass is reported as one block; the full grid replaces it when done.
  The tuned earlier-design campaign is paused (it resumes by trial) and runs last.
- **Outcome of the quick pass (2026-11-10, `data/shared-mps/mps-quick`, 1 block, all
  verified, 24 MPS clients logged): H7b not supported.** At 8 cores with N=4 each database
  kept 62% (threshold 81%), with 13 to 139 CPU fallbacks per database; at 4 cores with N=4,
  71% (threshold 92%). At 8 cores with N=2 each kept 94% (threshold 96%): $0.242 per
  billion against $0.237 for the 5-minute RocksDB run, and $0.248 for RocksDB measured in
  the same campaign.
LUDA's code is public (github.com/xpsair/luda, commit 89792ac). It is LevelDB 1.22 with
GPU flushes and compactions, and no block compression.

- **Build (`luda/setup.sh`).** moderngpu is pinned to 01aabbe (2019-09-12, before LUDA's
  code). Two changes were needed to LUDA's source to make it build and run on this machine,
  and nothing else is changed:
  - LUDA's one `mgpu::merge` call passes moderngpu's sm_35 launch shape (128 x 11). The
    default for newer GPUs needs 61,440 bytes of shared memory for LUDA's 32-byte
    record, over the 48 KiB limit, so it does not link.
  - `thread_write_file` gets the `return nullptr;` it is missing. GCC 13 treats the
    missing return as unreachable and crashes the first compaction.
- **Workload limits found before any measurement.** LUDA keeps each key in a fixed
  32-byte buffer and sizes its buffers for 1 KiB values in 15 MiB tables, as its own test
  does. YCSB's keys (up to 23 bytes plus 8 bytes of LevelDB metadata) overflow it.
  So LUDA does not run under gParaKV's YCSB driver without a further change, and we do
  not make one. The comparison uses `db_bench`, which LUDA builds, with its 16-byte keys
  and 1 KiB values.
- **Systems,** each through its own `db_bench`, on the same 4 cores and GPU with data on
  tmpfs:
  - LevelDB 1.22: the stock release LUDA forked (github.com/google/leveldb, tag 1.22). LUDA's
    own switch for turning the GPU off (`GPU_ACCELERATE` 0) deadlocks in the first
    compaction, so it is not used. This was found in a 500k-key trial before any measurement.
  - LUDA.
  - Native RocksDB (`lsm_db_bench`, `LSM_DB_BENCH_MODE=native_cpu`).
  - Full offload (`lsm_db_bench`, `LSM_DB_BENCH_MODE=cuda_merge`).
- **Settings.** No compression anywhere: LUDA has none, and LevelDB was built without
  snappy. The LevelDB-family systems use LUDA's table options (15 MiB memtable and files,
  10-bit Bloom filter). RocksDB uses the same memtable and file size and Bloom filter,
  with 4 background jobs and 4 subcompactions.
- **Measurement.** `fillrandom` of 10 M keys from one thread, then `readrandom` of 1 M
  keys. We report fill throughput and CPU time from `/usr/bin/time`. Correctness check:
  LevelDB's `db_bench` uses a fixed seed, so LUDA must find exactly as many keys as
  LevelDB in `readrandom`.
- **Hypothesis.** None; this is descriptive, as H12. The two code bases differ (LevelDB
  against RocksDB), so the comparisons that mean something are LUDA against LevelDB and
  ours against RocksDB, each on the same harness.
- **Repetitions.** 3, in shuffled order.
- **Outcome (written after the runs; data in `data/luda`).** All 12 runs passed the
  correctness check: LevelDB and LUDA each found 1,000,000 of 1,000,000 keys, and native
  and full offload each found 632,048. Medians: LevelDB 44.6k writes/s and 278 CPU-s,
  LUDA 116k and 183, native RocksDB 186k and 231, full offload 182k and 239. LUDA against
  LevelDB: 2.6x the writes, 1.5x less CPU. Full offload against native: 0.98x and 1.03x
  more CPU, consistent with H8 (no advantage without compression).

## Remote compaction and replication over RDMA (added before these runs)

Every result above comes from one machine. These experiments move compaction off the
database node and share it across replicas, over 100 Gb/s RoCE (ConnectX-6 Dx).

Systems (all verified against native RocksDB as above):

- **Remote merge (`remote_merge`):**
  - The database node keeps RocksDB's `CompactionJob`, file cuts and installation.
  - It sends each merge request and its input blocks to `lsm_compaction_server`, which
    runs `cuda_merge` (GPU) or `cpu_merge` (CPU) and returns the finished blocks.
  - Transports: RDMA (push by default, pull for comparison) or TCP.
  - No shared filesystem is needed.
- **Physical replication (compact once):** the primary mirrors every file write to the
  backups, which never compact.
- **Logical replication (per-replica compaction):** every write batch goes to the
  backups, which run their own RocksDB and compact it themselves.

Related work these experiments compare against (checked against the papers):

- **Shipping compaction results to replicas:**
  - Tebis (EuroSys'22): the primary compacts and ships its index to backups over RDMA.
  - RubbleDB (ATC'23): compacts once and ships SSTs to replicas over NVMe-oF.
- **Offloading compaction to other nodes:**
  - Nova-LSM (SIGMOD'21): offloads compaction to storage nodes over RDMA.
  - dLSM (ICDE'23): an LSM-tree on RDMA-disaggregated memory.
  - CaaS-LSM (SIGMOD'24): remote CPU compaction as a service for RocksDB.
- None uses a GPU, and we found no shared GPU compaction service.
- Our remote-CPU and compact-once-on-CPU configurations stand in for these designs.

Hypotheses:

- **H13:** remote GPU compaction over RDMA keeps at least 80% of the local GPU
  throughput gain (batched writes, LZ4, 4 cores on the database node).
- **H14:** for the same remote GPU compaction:
  - RDMA gives higher throughput than TCP;
  - RDMA uses less database-node CPU per operation.
- **H15:** one GPU server serves 4 database instances at no less than 80% of the
  single-instance throughput gain each.
- **H16:** with 2 backups, compact-once replication on the GPU server uses at most half
  the total cluster CPU per write of per-replica compaction.
- **H17:** at equal hardware cost, a remote GPU compaction server gives higher database
  throughput than a remote CPU compaction server.

Measurements:

| ID | Experiment | Repetitions |
|---|---|---|
| R1 | Transport: our RDMA (push, pull) and TCP vs `ib_write_bw`/`ib_read_bw`, 64 KiB-512 MiB | 3 |
| R2 | Isolated remote compaction, same workloads as the isolated sweep: local native, local GPU, remote CPU and remote GPU over RDMA and TCP | 3 warm runs |
| R3 | Whole database on the database node, 4 and 8 cores, LZ4 and ZSTD: native, remote GPU over RDMA, remote CPU over RDMA, remote GPU over TCP | 5 |
| R4 | 1, 2, 4, 8 database instances sharing one GPU server | 3 |
| R5 | Network capped at 10/25/50/100 Gb/s | 3 |
| R6 | Replication, 2 backups: per-replica compaction, compact once on CPU, compact once on GPU | 5 |

Metrics include CPU and energy on every node involved (database node, compaction server
and backups), and bytes on the network.

Hardware status when this was written:

- No host had both a usable GPU and RDMA: the A6000 host has no RDMA card, and the
  RDMA-capable GPU host has no GPU driver installed.
- Runs that need a GPU over RDMA wait for that hardware. Everything else (transport,
  remote CPU, and the CPU replication designs) runs now and is labelled as such.

### Outcomes so far (CPU compaction server)

- **H13, H15, H17:** not tested. They need a GPU compaction server reachable over RDMA.
- **H14 (RDMA against TCP):** supported with a CPU server. Over RDMA, the database node
  uses about half the CPU per GiB that TCP needs, and compaction is 10–25% faster.
- **H16 (cluster CPU):** tested only with compact-once on the primary's CPU, because the
  compact-once-on-GPU configuration needs GPU hardware.
  - Supported for batched writes: 3.4× less cluster CPU per write.
  - Not supported for single writes: 1.8× less, short of the stated 2×.

### Outcomes with a GPU server through a relay (r7; written after the runs)

Still no host has both a GPU and RDMA, so r7 (`rdma_campaign.py`) reaches the GPU host
through a relay: database node → RDMA → relay → TCP over 1 GbE (the only link to the GPU
host) → `cuda_merge` server. This design was not registered in advance; it is reported as
an exploratory measurement.

- **H14 (RDMA against TCP), database-node CPU, now with a GPU server:** supported. Over
  RDMA the database node uses 1.28–1.37 CPU-s per GiB, against 4.46–4.71 when the same jobs
  go to the GPU host over TCP (3.4–3.5× less). The TCP path runs over 1 GbE, not the
  100 GbE network; over 100 GbE with a CPU server (R2), TCP also needed about twice RDMA's
  database-node CPU.
- **H14, throughput:** not testable; the two paths use different links.
- **H13, H15, H17:** still not tested. Compaction time on a GPU+RDMA host is estimated
  from measured hops (1.26–1.54 s per compaction, against 5.28–9.26 s for native on the
  database node), but an estimate is not a test.

## Methodology v2 (added before the v2 campaigns)

All campaigns above are the **v1 methodology** and stay as they are. A methodology audit
(new per-role CPU, I/O and write-path instrumentation; `perf` profiles) found four problems,
which v2 fixes:

1. **Native was under-tuned at high core counts.** With `max_subcompactions = 4`, RocksDB's
   single L0→L1 compaction can use at most 4 threads, and writes are throttled while it
   runs. Pilot (50 M keys, batched writes, 40 s): native on 32 cores went from 0.84 M to
   1.45 M writes/s with subcompactions equal to the cores; full offload was unchanged.
   The v1 equal-cost comparison therefore overstates our advantage at 16–32 native cores.
2. **The per-second L0 file count was always 0** (a string property read as an integer).
   Stall statistics were correct; only that timeline column was wrong.
3. **Fixed-size runs** in the single-compaction benchmark and in YCSB.
4. **Memory-backed storage only** (`/dev/shm`).

### Tuning (Phase 3)

- **Search space, identical for every design** (`configs/system/tune-search.json`):
  4, 8, 16 and 32 physical cores (spilling to a second NUMA node above 18); client threads
  1× and 2× the cores (adaptive yield only at 1×); subcompactions 4 and equal to the cores;
  pipelined write off and on; background jobs equal to the cores; batched writes, LZ4,
  50 M keys; 20 s warm-up and 60 s measurement.
- **Selection rule:** per design and core count, the highest measured throughput among
  settings with stall time below 5% and passing verification.
- The chosen settings are frozen in `configs/system/tuned.json` before any v2 campaign
  runs, and the whole search is published. Trials overlapping other work on the machine are
  re-run and the originals excluded.

### Run length (Phase 4)

- **Whole database:** 120 s warm-up and 600 s measurement. Steady-state throughput is the
  median of per-minute rates over the last 8 minutes; a run whose per-minute trend exceeds
  5% is reported as not steady. Catch-up time and catch-up-inclusive throughput are
  reported separately, as before.
- **Workloads:** 60 s warm-up and 300 s measurement; MixGraph: 300 s per run.
- **Single compaction:** `lsm_compaction_bench --duration 120`.
- **YCSB (both drivers):** `maxexecutiontime = 300` seconds.

### Campaigns

| ID | Campaign | Designs | Cores | Repetitions |
|---|---|---|---|---|
| V1 | Headline, batched writes, LZ4, `/dev/shm`, tuned | native, full | 4, 8, 16, 32 | 3 blocks |
| V2 | Workloads: stream, metadata, time series (`docs/workloads.md`) | native, full | 8, 16 | 3 blocks |
| V3 | MixGraph: `zippydb`, `zippydb_write` (`lsm_db_bench`) | native, full | 8, 16 | 3 |
| V4 | SATA SSD (Zyra), direct I/O, 50 M keys, tuned | native, full | 8, 16 | 3 blocks |
| V5 | Replication R6 with parallel broadcast to backups (otherwise as R6) | as R6 | as R6 | 3 |
| V6 | Remote compaction without RDMA hardware: database on NUMA node 2, compaction server on the GPU's node 0 (8 cores), loopback TCP; native, local GPU, remote GPU, remote CPU (`results/rdma/loopback_gpu.py`) | 4 | database: 4 | 3 |

Every whole-database run records CPU by thread role, device bandwidth and utilisation,
throttled seconds, and GPU fallbacks.

### Hypotheses

- **H18:** with tuned settings for both, full offload sustains at least 1.3× native
  throughput at 8 and 16 cores (V1).
- **H19:** at 32 cores, tuned native spends more seconds throttled (below 25% of its mean
  rate) than full offload, by at least 2× (V1).
- **H20:** full offload gives at least 1.2× throughput or at least 25% less CPU per
  operation on the stream and metadata workloads, and is within ±10% of native on the
  time-series workload, where compaction does little merging (V2).
- **H21:** on MixGraph, `zippydb` (85% reads) is within ±10% of native and `zippydb_write`
  gains at least 1.1× (V3).
- **H22:** on the SATA SSD the gain is smaller than on `/dev/shm`, and the device, not the
  CPU, limits native throughput (utilisation above 80%) (V4).
- **H23:** with parallel broadcast, compact-once replication with single writes is within
  10% of per-replica compaction throughput (it was 25% slower in R6) (V5).
- **H24 (stands in for H13 until GPU-over-RDMA hardware exists):** over loopback TCP, remote
  GPU compaction keeps at least 80% of the local GPU throughput gain over native, and a
  remote GPU server gives higher throughput than a remote CPU server on the same 8 cores
  (V6).

### Outcomes so far (v2)

- **V5 / H23 (replication with parallel broadcast): not supported.** 18 runs, all backups
  identical to the primary. Time spent replicating fell 35% (batched, compact once) and 10%
  (single writes), but throughput did not change: compact once with single writes ran at 46k
  writes/s against 74k for per-replica compaction (38% slower; 25% in R6). Physical
  replication ships each WAL append inside RocksDB's serial write path, so only one round
  trip is in flight whether backups are contacted in parallel or not. Cluster CPU per write
  is unchanged: 3.3× less than per-replica for batched writes, 1.7× less for single writes.

The pilots that motivated v2 (`perf` profiles, subcompaction checks, small MixGraph and
workload runs) are not results and are not reported as such. Analysis, statistics and
exclusions are as in the main plan.

## Methodology v3 (added before the v3 campaigns)

The v2 campaigns were stopped after 6 headline trials, at the authors' decision, to
remove the host-side costs that profiling of the measured compaction exposed (AUDIT items
24–28). v3 measures the resulting system. The v2 tuning choice is reused unchanged for both
designs (`configs/system/tuned.json`; it was chosen before these changes, so if anything it
favours native), and both designs run with `allow_fallocate = false` (a RocksDB option that
helps both on tmpfs).

### Changes since v2 (all verified against native RocksDB with the differential matrix)

- Built blocks written in runs with one write each, instead of block by block.
- Bloom filter bits set on the GPU from the per-file key hashes (RocksDB's sizing and
  metadata unchanged).
- Sorted runs merged on the GPU instead of fully sorted.
- Output block checksums computed by a warp instead of one thread.
- Pinned buffers grow by powers of two.
- Flush compression through the GPU output path.

### Campaigns

| ID | Campaign | Designs | Settings | Repetitions |
|---|---|---|---|---|
| X1 | Isolated compaction: 32 B, 128 B, 1 KB LZ4; 128 B ZSTD; 128 B none; 128 B LZ4 with 10% deletes | native, full | 1 subcompaction (one job, one core for native) | 1 cold + 3 warm |
| X2 | Concurrent compaction, 2.6 GiB input: 128 B LZ4 and ZSTD | native, full | 8 subcompactions on 8 cores | 1 cold + 3 warm |
| X3 | Whole database, LZ4, closed loop, 120 s warm-up + 300 s | native, full | 4, 8, 16 cores, tuned | 2 blocks |
| X4 | Whole database, LZ4 above and ZSTD at the bottom (`bottommost_compression`) | native, full | 4, 8 cores, tuned | 2 blocks |
| X5 | Open-loop tail latency, LZ4, 8 cores, 60 s warm-up + 180 s, at 430k, 600k and 770k writes/s (50%, 70% and 90% of tuned native's pilot maximum) | native, full | tuned | 2 blocks |

### Hypotheses

- **H25 (host CPU per compacted GiB, X1):** full offload uses at least 8× less than native
  for 128 B LZ4, and at least 12× less for 32 B LZ4 and for 128 B ZSTD.
- **H26 (time of one compaction, X1):** at least 7× faster than native's single-threaded
  job for 128 B LZ4, and at least 10× for 32 B LZ4 and 128 B ZSTD.
- **H27 (cores one GPU replaces, X2):** the GPU's concurrent compaction throughput equals
  that of at least 12 native cores for LZ4 and at least 15 for ZSTD (GPU GiB/s divided by
  native GiB/s per core from X1).
- **H28 (whole database, X3/X4):** at 8 cores, full offload gives at least 1.4× throughput
  and at least 1.6× less CPU per write than native, for both codec setups.
- **H29 (tail latency, X5):** at 430k and 600k writes/s, full offload's p99.9 write latency
  is at least 2.5× lower than native's.

Not claimed: a 10× whole-database gain. With compaction removed from the CPU, RocksDB's
own write path (memtable insert and write queue, about 2.3 µs per write) and flush remain,
which bounds the whole-database gain near 2×. The order-of-magnitude results are about
compaction itself (H25–H27).

### Outcomes (v3)

Every run matched native RocksDB (isolated: version and lookup digests; whole database:
online read checks and full verification). Data in `data/v3/`, numbers in
`data/v3/summary.md`.

- **H25 supported.** Host CPU per GiB of input: 8.8× less for 128 B LZ4 (10.58 against
  1.21 CPU-s/GiB), 14.2× for 32 B LZ4, 15.5× for 128 B ZSTD. Also 4.4× for 1 KB LZ4,
  4.3× with no compression and 8.9× with 10% deletes (not pre-registered).
- **H26 supported.** One compaction job: 8.0× faster for 128 B LZ4 (6.96 against
  0.87 s), 11.7× for 32 B LZ4, 10.7× for 128 B ZSTD.
- **H27 supported.** With 8 subcompactions the GPU compacted 1.42 GiB/s of LZ4 input
  (using 2.0 host cores) and 0.89 GiB/s of ZSTD input (1.3 cores): the throughput of
  15.0 and 17.7 native cores.
- **H28 supported.** At 8 cores: 1.51× throughput and 1.90× less CPU per write with LZ4;
  1.67× and 2.23× with LZ4 above and ZSTD at the bottom. At 4 and 16 cores: 1.53× and
  1.79× throughput with LZ4, 1.64× at 4 cores with ZSTD at the bottom.
- **H29 not supported.** p99.9 write latency (median of 2 runs) at 430k writes/s: 73.0 ms
  for full offload against 6.0 ms for native; at 600k: 290.5 against 44.0 ms.
  - One run at each of these rates had a p99.9 of 3.4 and 10.5 ms. The other run had a
    single 0.3–0.6 s pause of all writers, which by itself sets the p99.9.
  - During the pauses RocksDB recorded no write stall, and other users' load was below
    1% of the machine.
  - A post-hoc diagnostic (2 more runs at 600k with pinned allocations traced) had no
    pause (p99.9 12.6 and 9.4 ms), so the cause is not yet known.
  - p99 was lower at every rate (1.9 against 2.5 ms; 3.9 against 15.7; 14.7 against
    102.8). At 770k writes/s (90% of native's maximum) p99.9 was 39.3 against 172.0 ms.
- **Not pre-registered:** in the 16-core closed-loop runs, p99.9 write latency was 9.2 ms
  against 209.7 ms for native.

### Additions after the v3 outcomes (registered before these runs)

- **Deviation: more repetitions.** X3, X4 and X5 had 2 blocks each. Three more blocks of
  each are run (`*-more`, schedule seed 2) with the same build and settings. Outcomes are
  reported over all 5 blocks, and over the first 2 as registered; a hypothesis is called
  supported only if it holds in both.
- **The pause (H29): cause found and fixed.** The benchmark now records where every thread
  sleeps whenever no write completes for 150 ms. In 4 runs every warm-up had 3–4 pauses of
  0.2–0.5 s. During each, writers were blocked in page faults (`do_user_addr_fault`) and
  `mmap` (`rwsem_down_write_slowpath`) while a compaction pinned 512 MiB–1 GiB of host
  memory with `cudaHostAlloc`, which holds the process's memory-map lock. Fix: with
  `LSM_GPU_PINNED_PREALLOC_MB=1024`, each GPU merge engine is created and pins its buffers
  when the database opens. In 4 runs with the fix (430k and 600k writes/s) there was no
  pause and no pinned allocation after startup; p99.9 was 3.0–3.2 and 11.0–12.6 ms.
  - Consequence: X5 is re-run in full (5 blocks, schedule seed 3, `v3-openloop-fixed`)
    with the fix. H29 is judged on that re-run; the original X5 stays reported.
  - The 3 extra blocks of X3 and X4 also use the fixed build. The fix changes only when
    pinned memory is allocated, not compaction itself.
- **X6, workloads** (stream, metadata, time series; `docs/workloads.md`): 8 and 16 cores,
  60 s warm-up + 300 s, 3 blocks; tests H20 as stated in v2.
- **X7, MixGraph** (`zippydb`, `zippydb_write`, `lsm_db_bench`): 8 and 16 cores, 300 s,
  3 repetitions; tests H21 as stated in v2. `db_bench` keeps RocksDB's default
  `allow_fallocate` for both designs.
- **X8, SATA SSD with direct I/O:** LZ4, 8 and 16 cores, 3 blocks; tests H22 as stated in
  v2. Our path still reads compaction input with buffered reads (`docs/gpu-compaction.md`,
  Limits).

### Outcomes of the additions

All runs verified against native RocksDB. Numbers: `data/v3/summary.md`.

- **H28 (with 5 blocks): supported in both the first 2 and all 5 blocks.**
  - 8 cores: 1.51× throughput and 1.90× less CPU per write (LZ4); 1.67× and 2.21×
    (ZSTD at the bottom).
  - 4 and 16 cores: 1.56× and 1.79× (LZ4); 4 cores with ZSTD at the bottom: 1.65×.
- **H29 (X5 re-run with the fix, 5 blocks each): not supported**, because it required both
  rates.
  - p99.9 at 430k writes/s: 3.15 against 5.51 ms (1.75×, below the 2.5× threshold).
  - At 600k: 11.0 against 41.9 ms (3.8×).
  - Not pre-registered: at 770k, 26.2 against 251.7 ms (9.6×); p99 was 1.4×, 5.4× and
    10.9× lower at the three rates.
  - No run had a pause.
- **H20 (workloads): partly supported.**
  - Stream state store: 1.38× (8 cores) and 1.55× (16 cores) throughput, 1.30× and 1.53×
    less CPU per operation.
  - Metadata: 1.48× and 1.77× throughput, 1.40× and 1.69× less CPU.
  - Both meet the prediction. The time-series prediction (within ±10% of native) was wrong:
    it gained 1.42× and 1.48× throughput with 1.59× and 1.54× less CPU. Native spent
    2.5–2.75 µs of CPU per operation compacting (about 37% of its CPU), ours 0.2 µs:
    retention deletes and batched appends still make compaction a large share.
  - Write amplification during the window was higher for ours in every workload (time
    series 4.8 against 2.4; stream 2.7 against 2.3; metadata 3.9 against 3.6). The likely
    reason is that native postpones compaction beyond the window.
- **H21 (MixGraph): supported.**
  - `zippydb` (85% reads): 1.05× and 1.10× (within ±10%).
  - `zippydb_write`: 1.34× and 1.70× (at least 1.1×).
  - CPU per operation is not compared: `db_bench` client threads keep their cores busy in
    both designs.
- **H22 (SATA SSD): supported.**
  - Both designs keep the disk 100% busy (about 220–250 MiB/s of writes and 210–270 MiB/s
    of reads, from `iostat`), so throughput is equal (0.93× and 1.04×).
  - Ours uses 1.87× and 2.00× less CPU per write, and p99.9 write latency was 28 against
    48 ms (8 cores) and 84 against 336 ms (16 cores).
  - The disk statistics come from the campaign's `iostat` log (`v3-ssd/device.json`),
    because btrfs hides the disk from the benchmark's own device lookup.

### NVMe follow-up on malphite (registered 2026-11-10, before these runs)

The tuned NVMe confirmation on malphite (`data/malphite-nvme/retune`, 8 cores, 3 blocks)
gave 1.07× throughput (95% CI 1.06–1.12) and 1.46× less CPU per write. Before any of the
runs below, analysis of that data showed:

- Ours had 863 memtable-limit write delays against native's 98, while native had more
  L0-file-count delays (194 against 100).
- Ours drove the NVMe harder: median write latency 3.0 against 0.8 ms, read latency 11.4
  against 5.3 ms, queue depth 43 against 24, and `%util` 81% against 69%.
- Write amplification over ingest plus catch-up compaction was 3.8–4.0 for ours against
  3.2–3.3 for native. The selected settings differ in subcompactions (4 for ours, 8 for
  native).

Four checks follow, all on malphite with the build and golden database of the confirmation.
They use 50 M records, 120 s warm-up plus 300 s, 3 blocks and schedule seed 5. Settings are
frozen from `tuned-malphite.json` unless stated. The confirmation stays the reported NVMe
result; these checks explain it and do not replace it, and no setting is re-selected from
them.

- **N1, same machine in memory.** The confirmation grid with data on `/dev/shm`. tmpfs has
  no direct I/O, so I/O is buffered, as in the v3 in-memory campaigns.
  - Rule: if ours' throughput ratio is at least 1.30×, the small NVMe gain is attributed
    to the storage path. If it is at most 1.15×, it is attributed to the machine.
    Otherwise it is reported as mixed.
- **N2, subcompactions.** The NVMe confirmation with ours at subcompactions = 8 (every other
  setting frozen), paired with frozen native in each block.
  - Rule: if ours' ingest-plus-compaction write amplification comes within 5% of native's,
    the gap is attributed to the subcompaction setting. Throughput is reported either way.
- **N3, 4 cores on NVMe.** Direct I/O, with the registered 4-core settings of
  `v3-headline.json` for both designs. These were tuned on the main server, not malphite;
  this is stated wherever N3 is reported.
  - Descriptive: tests whether a CPU-bound regime exists on this NVMe drive.
- **N4, device ceiling.** `fio` on the same file system with direct I/O, 1 MiB requests,
  queue depth 32, 60 s each: sequential write, then mixed workloads at the read:write byte
  ratios of the confirmation (`iostat` medians): 32% reads (ours, about 765 MB/s in
  total) and 50% reads (native, about 880 MB/s in total).
  - Rule: if ours' combined read plus write bandwidth is at least 80% of the mixed
    ceiling, the drive is called saturated for ours.
- **Change before N3 ran (2026-11-10, 09:45):** N3 is dropped and not run, to make time
  for N5. N2 runs to completion as registered.
- **N5, fixed rates on NVMe.** Open loop at 400k, 630k and 800k writes/s, about 45%, 70%
  and 90% of native's measured NVMe maximum (0.89–0.92 M). Both designs use the frozen
  settings in `tuned-malphite.json`, with direct I/O. 60 s warm-up plus 180 s, as X5;
  2 blocks, schedule seed 6.
  - Reported per rate: achieved rate, p99 and p99.9 write latency, CPU per write, cores
    busy, stall fraction, and the drive's write latency, queue depth and bytes from
    `iostat`.
  - No directional hypothesis. If ours' extra write amplification loads the drive more
    at the same rate (higher latency or queue depth), that is reported as a cost.
  - A rate a design cannot sustain (achieved below 98% of offered) is reported as such,
    not dropped.
- **Change before N5 ran (2026-11-10, 10:10): equal I/O paths.** With direct I/O on,
  native RocksDB reads compaction input from the drive (`use_direct_reads`), while our
  GPU path reads its input through the page cache. The confirmation shows this: native
  compaction read 3.1–3.3 bytes per user byte through RocksDB's reader against 0.05 for
  ours, and the drive served about 445 against 245 MB/s of reads. That favours ours on
  disk. So:
  - **N6, equal-I/O confirmation:** the confirmation grid with `use-direct-io` false for
    both designs, so both read and write through the page cache and both still write to
    the NVMe drive. 3 blocks, schedule seed 8, every other setting frozen. This is the
    like-for-like NVMe result; the direct-I/O confirmation stays reported, with the
    asymmetry stated.
  - **N5 also runs with `use-direct-io` false** for both designs, after N6.
  - A direct-read path for our GPU input, which would allow a like-for-like run with
    direct I/O, is future work.

### Whole database over a direct RDMA link (registered 2026-11-10, before these runs)

r8 ran only through the relay and its 1 Gb/s hop (210k against 545k writes/s). It is
repeated with the database on pyke and the GPU server on malphite over 100 Gb/s RoCE.

- **Designs:** native, and `remote_gpu_rdma` (`cuda_merge` server reached directly).
- **Settings:** as r8 (50 M records, 4 writer threads, 4 background jobs, batches of 100,
  WAL off, 30 s warm-up plus 120 s, full verification, 3 repetitions in shuffled order).
  One change: max_subcompactions = 4 for both designs, because r8 used RocksDB's default
  of 1 (AUDIT item 16).
- **Starts** after the malphite NVMe follow-up ends, so the two do not share the GPU host.
- **Reported:** throughput, write stalls, and database-node CPU per write, with every run's
  verification and fallback count.
- **Hypothesis H13b:** remote GPU throughput is at least native's (median ratio ≥ 1.0),
  with less database-node CPU per write. If it is not, that is reported as a loss.
- **Outcome (2026-11-10, `data/rdma/r8-direct`): supported.** Medians of 3: 802k against
  459k writes/s (1.75×); database-node CPU per write 4.04 against 8.23 µs (2.04× less);
  4.46 µs including the GPU server's 51 s of CPU. Every run verified all 50 M keys. The
  first attempt did not start (missing `/dev/shm/sa29ali` on pyke) and produced no data.

### Write amplification: when level 0 is compacted (added 2026-11-10, before these runs)

On NVMe (N6) ours writes 5.5 bytes per user byte against RocksDB's 4.0, and in memory
(N1) 6.4 against 4.05. Flush bytes are equal; the extra is compaction. N2 ruled out
subcompactions. Hypothesis for the cause: ours finishes compactions sooner, so each level
0 to level 1 compaction starts as soon as the trigger (4 files) is reached and takes less
new data, and level 1 is rewritten more often per user byte.

- **Run** (zyra, in memory, 8 cores, LZ4, batched writes, the paused shared-GPU chain
  resumes after): native and full offload with their `v3-headline.json` 8-core settings,
  each at `l0-trigger` in {4, 8, 12} with `max-bytes-for-level-base` = trigger x 64 MiB
  (the write buffer size, so level 1 matches a full level 0); 4 is RocksDB's default.
  30 s warm-up plus 120 s, verification on, 2 blocks, schedule seed 110.
- **Reported:** write amplification over the window, throughput, CPU per write, stall
  fraction, for every cell.
- **Hypothesis H29:** some trigger brings ours' write amplification within 10% of
  native's at the same trigger, with ours' throughput still at least native's.
- **Selection rule, fixed now:** each design's setting is the trigger with the lowest
  write amplification whose throughput is within 5% of that design's best trigger.
  Both designs get the same choice of settings; the README reports both selections.
- **Extension (added 12:10, after block 0 and before block 1 finished):** block 0 showed
  ours' write amplification still falling at trigger 12 (6.35, 5.24, 4.22). Added trigger
  16 for both designs (`max-bytes-for-level-base` 1 GiB), same protocol, 2 blocks, seed 111,
  run after the main grid. Trigger 20 is not run: the benchmark leaves RocksDB's slowdown
  trigger at its default of 20 files. The selection rule above applies to all four triggers.

### Cost at matched throughput, tuned (added 2026-11-10, before these runs)

Tuned RocksDB tops out near 1.60M writes/s on 32 cores (`shared-mps/native32`). The cost
question at matched throughput is how few cores ours needs to reach that.

- **Run** (zyra, in memory, LZ4, batched writes, X3 protocol: 120 s warm-up plus 300 s,
  verification on, 3 blocks, schedule seed 112), after the level-0 trigger grid:
  - Ours on 12 cores: `v3-headline.json` 16-core settings with threads and background
    jobs scaled to 12 cores (24 and 12).
  - Ours on 32 cores: the same settings scaled to 32 cores (64 and 32).
  - RocksDB on 32 cores with `l0-trigger` 8 and `max-bytes-for-level-base` 512 MiB,
    otherwise its tuned 32-core settings: the trigger RocksDB preferred in the level-0
    grid, so it is not held to a setting it does better without.
- **Reported:** writes/s, CPU per write, stalls, cost per hour and per billion writes at
  `prices.json`, and the cost of ours at the core count that matches RocksDB's best
  32-core throughput (its default-trigger and trigger-8 runs, whichever is higher).
- **Hypothesis H30:** ours on 12 cores reaches at least RocksDB's best 32-core throughput,
  at less than 0.7x its cost per hour. If it does not, the README says so.
- **Changes before any cost data (12:18):** the level-0 trigger grid was stopped after
  block 0 and 3 runs of block 1, to start the cost runs sooner. Ours on 12 cores uses 25
  threads, not 24: the benchmark requires the 50 M records to divide evenly by the thread
  count, and the first attempt with 24 failed at start-up with no data. The 12-core runs
  go first, then the 32-core pair.

### NVMe: where the CPU, not the drive, is the limit (added 2026-11-10, before these runs)

On the NVMe server at 8 cores with LZ4 both designs reach the drive's limit (N6: 1.02x).
Three cells test whether ours' throughput gain returns when the CPU is the limit or when
ours writes fewer bytes.

- **Run** (NVMe server, after N5, same I/O path for both: `use-direct-io` false; 50 M
  records, batched writes, verification on; 60 s warm-up plus 180 s; 2 blocks, schedule
  seed 113). Settings are the NVMe server's tuned 8-core settings (N6), with threads and
  background jobs halved at 4 cores:
  - **C4:** 4 cores, LZ4.
  - **BZ:** 8 cores, LZ4 with ZSTD on the last level (`bottommost-compression zstd`).
  - **TR:** 8 cores, LZ4, each design at its best level-0 trigger from the trigger grid
    (RocksDB 8, ours 12; `max-bytes-for-level-base` trigger x 64 MiB).
- **Reported:** writes/s, CPU per write, write amplification, drive MB/s and utilisation,
  every cell, whatever the outcome.
- **Hypothesis H31:** in at least one cell ours' throughput is at least 1.2x RocksDB's.
- **Measured outcome (2026-11-10, `data/malphite-nvme/h31`):** all 12 trials passed
  verification of 50 M keys with zero GPU merge fallbacks. Medians of two runs per arm:
  C4 713k against 498k writes/s (1.43x), BZ 818k against 751k (1.09x), TR 1,069k against
  956k (1.12x). C4 exceeds the point threshold. The small repetition count, inherited
  settings and cached working set limit generalisation. TR write amplification is
  3.79 against 2.65, so the extra-writing issue is not resolved.
- **N5 completed (`data/malphite-nvme/followup/n5`):** all 12 trials verified 50 M keys.
  At 400k, 630k and 800k offered writes/s, native/full median p99.9 latencies are
  8.91/8.13, 638/336 and 6,174/1,275 ms. Achieved rates are near the offered rates, but
  multi-second tails at 800k are not an acceptable low-latency result.

### Contention, write amplification and baselines on zyra (added 2026-11-10, before these runs)

- **Profile (P):** RocksDB and ours at 8 cores, tuned settings, one 60 s window each with
  `perf record -g` and RocksDB statistics at full level (mutex wait, write stall, write
  group counters). Descriptive; no hypothesis.
- **Write amplification (W):** new benchmark settings for RocksDB's level-0 slowdown and
  stop triggers. Both designs at triggers 16 and 24 with slowdown at 2x and stop at 3x the
  trigger, `max-bytes-for-level-base` trigger x 64 MiB, 8 cores, 30 s plus 120 s, 2 blocks,
  seed 114. Replaces the queued trigger 16 runs. H29's selection rule applies across all
  triggers 4 to 24.
- **Baselines (B):** at 8 cores, RocksDB with universal compaction (new setting) and
  RocksDB with BlobDB (`blob-min-bytes` 64), against ours with its default and its best
  trigger. 30 s plus 120 s, 2 blocks, seed 115. Ours with BlobDB is tried once for 20 s;
  if it falls back or fails it is reported and not run further.
- **Changed before data:** ours on 32 cores is dropped from the cost runs today; RocksDB
  on 32 cores at trigger 8 stays.

- **Implementation amendment (2026-11-10, before P/W/B):** the existing cost32 and
  default-trigger confirmation finish before the new queue starts. Profiling uses
  30 s warm-up plus a 60 s measured window and full verification. CPU samples are
  filtered to the recorded window; raw profiles are retained. The scheduler tracepoint
  is unavailable without changing host permissions, so off-CPU durations are not claimed.
  Full RocksDB statistics span open through catch-up, while sampled write timers cover
  the measured window. Instrumented runs are diagnostic, not throughput comparisons.
  Universal and BlobDB baselines each get a separately preloaded, verified database
  with the same keys and values but their own storage layout. Their settings are
  exploratory baselines, not equally tuned optima. These preloads add runtime.
- **Build-overlap disclosure:** some cost12 trials overlapped the new binary's build or
  CPU smoke tests on another NUMA node. Core separation does not eliminate shared-memory
  or power effects. Retain the measurements, but require clean confirmation before
  treating H30 as final. The original binary remained unchanged throughout cost12/cost32.
- **N6 analysis correction:** aligned device samples show almost no physical reads,
  about 59% busy time for native and 88% for full offload. Cached reads and device busy
  time do not establish that both designs saturate the drive. The previous mixed-I/O
  fio ceilings are not a like-for-like ceiling for buffered N6 or the H31 cells.
- **Registration timing:** H31 was written locally before launch, but its Git commit
  followed launch. P/W/B have not started at this amendment. The earlier trigger-16
  extension completed before the queue hand-off; it is retained separately from W,
  whose slowdown and stop settings differ.
- **Profile execution:** both 60 s profile runs verified 50 M keys. CPU records cover
  each measured window, but some library stack frames produce DWARF decoding warnings;
  raw profiles are retained for re-analysis. They do not provide off-CPU durations.
  BlobDB's write amplification will not be compared using the SST-only counter, which
  omits blob-file writes.
- **W completed (`data/wa-trigger/w`):** all eight runs verified 50 M keys with no GPU
  merge fallbacks. At trigger 16, native/full median write amplification is 2.52/3.64;
  at 24 it is 2.17/3.09, with 971k/1,467k writes/s. Neither setting reaches the within-10%
  target. These measurements do not establish that the higher write amplification is fixed.
- **Baseline retry amendment (2026-11-10, after the first B failures):** kernel logs
  identify `CONSTRAINT_MEMORY_POLICY` OOM kills on NUMA node 0 for BlobDB and universal
  trials, despite free memory on other nodes. All B arms, including both offload arms,
  are rerun in a separate `base-b-preferred` campaign with `memory: preferred`, keeping
  cores, data, settings, durations, repetitions and seed unchanged. The GPU BlobDB smoke
  is retried under the same policy. Verified profile scratch copies are removed first;
  profile artifacts and raw samples remain. The original failed cohort is retained and
  is not mixed into the retry medians.

### GPU multiplexing (registered 2026-11-10, before M1 to M4)

One database uses 23 to 41% of the GPU, and every CPU fallback in the earlier sharing runs
(separate processes and MPS) was a GPU memory allocation failure while the GPU was 51 to 69%
busy. Each database process holds its own CUDA context and engines, and each engine keeps
device buffers sized for the largest job it has run: 11 to 17 times the job's compressed
input (`data/multiplex/memory`). The shared service (`lsm_compaction_server --backend
cuda_merge`, docs/remote-compaction.md, "Sharing one GPU") holds one context and K engines
for every database, schedules jobs (`fifo`, `fair`, `stall`), and re-queues a job that runs
out of device memory instead of falling back.

- **M0 (capacity, before M1, not a hypothesis test):** 138 compaction requests recorded from
  an 8-core whole-database run (median 96 MiB, largest 697 MiB) replayed by 16 concurrent
  clients for 60 s against the service with K in {1, 2, 3, 4, 6, 8}, 3 repetitions each.
  **Rule for K:** M1 to M4 use the smallest K whose median input GiB/s is at least 95% of
  the best K's.
- **M1 (local, zyra):** N databases of 4 cores (N in {1, 2, 4, 6}) and 8 cores (N in {1, 2,
  4}); each database on whole cores within one NUMA node, the same cores in every arm, with
  4 cores of the GPU's node reserved in every arm for the server. Arms: separate processes,
  MPS, service-fifo and service-fair with K engines; RocksDB at the smallest and largest N.
  Tuned settings of `configs/system/v3-headline.json` per core count; 50 M keys per
  database, 30 s warm-up plus 120 s, every key verified, 3 blocks, schedule seed 110
  (`results/multiplex/grids.py`). N = 8 at 4 cores is not run: eight databases do not
  fit in zyra's 94 GB `/dev/shm`.
- **M2 (remote):** N databases of 4 cores on pyke (N in {1, 2, 4, 8}, alternating its two
  NUMA nodes) sharing one service on malphite over 100 Gb/s RDMA (4 server cores, K
  engines), fifo and fair; RocksDB on pyke at N = 1 and 8. Same settings and protocol as M1,
  3 repetitions in shuffled order (`rdma_campaign.py r9`). All databases share pyke's one
  network card.
- **M3 (isolation, zyra):** through the service with K = 1 (deliberately contended), one
  heavy tenant (closed loop) and three light tenants (open loop at 50% of the 4-core
  service-fair N = 1 median from M1), 4 cores each, with each policy, and each light tenant
  alone at the same rate. 3 blocks.
- **M4 (burst, zyra):** as M3 under fair and fifo, with the heavy tenant starting 60 s after
  the light tenants and running for 60 s plus its 30 s warm-up; light tenants run 30 s plus
  180 s. Reported per second from the benchmark timeline. Descriptive.
- **Reported:** per-database writes/s and its share of the same arm's N = 1, aggregate
  writes/s, CPU fallbacks, out-of-memory re-queues, GPU utilisation, database CPU per write
  and server CPU, queue wait per tenant, p99 and p99.9 write latency, and cost per database
  write with the GPU and the server's 4 cores divided by N (`prices.json`).

Hypotheses (medians over blocks or repetitions):

- **X1 (memory):** every service run in M1 and M2 has zero CPU fallbacks.
- **X2 (local capacity):** service-fair, 8 cores, N = 4: each database keeps at least 81% of
  service-fair's N = 1 writes/s; and service-fair is above MPS at N = 4 (MPS kept 62% in the
  quick pass).
- **X3 (remote capacity; H15):** pyke to malphite, 4 cores, N = 4: each database keeps at
  least 80% of the N = 1 remote writes/s.
- **X4 (isolation):** in M3 the light tenants' p99.9 write latency is within 1.5 times
  their solo value under fair and under stall, and not within 1.5 times under fifo.
- **X5 (cost):** service-fair, 8 cores, N = 4 costs no more per write than RocksDB on the
  same cores: each database at least 1,125k writes/s (RocksDB tuned 837k; the GPU and 4
  server cores divided by 4), which is 89% of ours' tuned single-database 1,260k.

**Outcomes (2026-11-12; `data/multiplex`, `multiplex/analyze.py`; every run checked all
keys):**

- **M0:** K = 4 (2.42 GiB/s; the best was 2.48 at K = 6; K = 8 re-queued 14 jobs for
  memory and fell to 2.13).
- **X1 supported:** 0 CPU fallbacks in 66 service runs (42 in M1, 24 in M2).
- **X2 partly supported:** service-fair at 8 cores, N = 4 kept 91% of its N = 1
  (threshold 81%), but its 1,121k writes/s per database is below MPS's 1,149k. MPS kept 89%
  here, not the quick pass's 62%, for two reasons. In this build a GPU out-of-memory error
  inside a database process also releases idle buffers and retries (one MPS database
  re-queued 112 jobs and fell back once). Each database also sits within one NUMA node.
- **X3 supported:** 94% (894k against 947k writes/s per database). At N = 8, 89%, and
  2.10× RocksDB on the same cores.
- **X4 not supported:** the light tenants' worst p99.9 was 4.31× (fifo), 4.46× (fair) and
  4.15× (stall) their solo 13.6 ms. The stall policy never ran a job early, because no
  tenant stalled. The light tenant on another NUMA node stayed at 1.1–1.3× solo; the two on
  the node of the heavy tenant and the service were at 4.2–4.5×. E2 below shows this is not
  the queue.
- **X5 not supported:** 1,121k against 1,125k writes/s per database, $0.238 per billion
  writes against RocksDB's $0.234 (N = 1) and $0.245 (N = 4) measured in M1. FIFO reached
  1,144k ($0.233), and MPS 1,149k ($0.210).
- **M4:** the light tenants kept 363k writes/s throughout. Their combined pending
  compaction rose from 1.43 to 2.13 GiB under fifo and from 1.32 to 1.90 GiB under fair,
  while the heavy tenant ran. Their p99.9 was 44 ms under both.

### Remote capacity curve with GPU telemetry, M5 (registered 2026-11-14, before any M5 run)

M2 counted only the writing window and recorded no GPU utilisation. Re-analysis of M2
(`multiplex/analyze.py`, AUDIT item 36) shows that at N = 8 the service's 4 engines were
86–87% busy and left 10.7–11.3 s of compaction when writing stopped (1.4–2.2 s at N ≤ 4).
Counting that compaction, each database reached 786–788k writes/s against 391k for RocksDB
(2.01×) and kept 84–85% of N = 1. The sharing argument needs the capacity of one service
measured directly, and the claim that one database leaves the GPU mostly idle needs GPU
utilisation in the remote setting.

- **Run** (`rdma_campaign.py r9`, client pyke, service on malphite's RTX PRO 6000 Blackwell
  over 100 Gb/s RDMA, 4 service cores; protocol, settings and builds as M2: tuned 4-core
  settings (`R9_FLAGS`), 50 M keys per database on `/dev/shm`, 30 s warm-up plus 120 s,
  every key verified; 3 repetitions in shuffled order; `--gpu-telemetry`, which samples GPU
  utilisation and memory on malphite once a second, after the databases are copied):
  - **Main:** service-fair with K = 4 at N in {1, 4, 8, 10, 12}; RocksDB at N in {1, 8, 12}:
    `--counts 1,4,8,10,12 --policies fair --engines 4 --native-counts 1,8,12 --seed-base 1000
    --results-name r9-capacity.jsonl --out data/multiplex/m5`.
  - **Engines:** service-fair with K = 8 at N in {8, 12}, RocksDB at N in {8, 12} in the same
    blocks: `--counts 8,12 --policies fair --engines 8 --native-counts 8,12 --seed-base 1100
    --results-name r9-capacity-k8.jsonl --out data/multiplex/m5`. M0 chose K = 4 on the
    48 GiB A6000; the RTX PRO 6000 has 96 GiB.
  - FIFO is not run: it was within 0.5% of fair at every N in M2.
  - **Before the runs:** the hosts file lists 12 four-core database slots on pyke, alternating
    its NUMA nodes. If pyke's `/dev/shm` cannot hold N database copies with 25% headroom
    (checked with `df` against the golden database's size), the largest N that fits is run and
    each larger N is reported as not run, with the reason.
- **Reported** (`multiplex/analyze.py`, every N and arm): per-database writes/s in the window
  and counted to the end of the compaction left when writing stops; share of N = 1;
  that leftover compaction (s); service input GiB/s; engine busy (summed engine device time
  per second, divided by K); mean GPU utilisation inside the window and peak GPU memory; server
  cores busy; CPU fallbacks and out-of-memory re-queues; worst p99.9 write latency; cost per
  write at `prices.json` and the GPU price at which each N breaks even with RocksDB; and cost
  per GiB/s of compaction (`cost_model.py`).
- **Primary measure:** per-database writes/s counted to the end of the leftover compaction
  ("backlog-inclusive").

Hypotheses (medians over repetitions):

- **Y1 (premise: one database leaves the GPU mostly idle):** at N = 1, mean GPU utilisation
  inside the window is at most 40%.
- **Y2 (replication of M2):** at N = 8 with K = 4, backlog-inclusive writes/s per database is
  at least 1.8× RocksDB's at N = 8, with zero CPU fallbacks.
- **Y3 (saturation):** with K = 4, backlog-inclusive writes/s per database at N = 12 is below
  80% of N = 1.
- **Y4 (engines):** at N = 12, K = 8 gives at least 10% more backlog-inclusive writes/s per
  database than K = 4, with zero CPU fallbacks and zero out-of-memory failures.

Decision rules:

- **Capacity** of one service is reported as the largest N, for each K, at which
  backlog-inclusive writes/s per database stays at or above 80% of N = 1, with zero CPU
  fallbacks. The README and the paper state this N in place of "8 databases".
- If Y2 fails, the "2.0× per database" sharing claim is replaced by the M5 value at N = 8,
  whatever it is.
- If Y1 fails, the paper does not claim that one database leaves the GPU mostly idle. It
  states the measured utilisation, and justifies sharing only by the measured cost per GiB/s
  of compaction.
- The cost conclusion follows the measured break-even GPU price at the capacity N. No cost
  hypothesis is registered, because the conclusion depends on the price used.

Pre-run checks (2026-11-14, before the first M5 trial; the registration above was pushed at
11:51 EST):

- `/dev/shm` on pyke: 94 GB free. The 50 M-key database is 4.67 GB (M2's `levels_before`),
  so 12 copies with 25% headroom need 70 GB: every N is run. M2's databases grew to at most
  5.5 GB by the end of a run.
- Builds unchanged since M2: `build/zyra-rdma/lsm_system_bench` (2026-11-10 21:58) and
  `build/zyra-cuda/lsm_compaction_server` (2026-11-10 20:46).
- Database slots: 12 four-core slots on physical cores, alternating NUMA nodes; the first 8
  are M2's.
- Smoke test of the GPU sampler (1 M keys, 5 s plus 10 s, one database, separate output
  directory, not part of M5): 17 timestamped samples covering the database's window, every
  key verified, no CPU fallback.
- Launched at 11:55:57 EST with `~/rdma-private/m5.sh` (the two commands above, in order).
- Analysis clarification, written while the first K = 4 trials ran and before any K = 8 data:
  K = 8 is not run at N = 1, so its capacity rule uses K = 4's N = 1 as the base
  (`multiplex/analyze.py`, `m5_hypotheses`).

**Attempt 1 stopped (2026-11-14, 12:10 EST; data kept in `data/multiplex/m5-attempt1`).**
Three trials completed before the run was stopped:
- **service-fair, N = 8:** every database exited normally, but 17 compactions fell back to the
  CPU ("server disconnected", then "connection rejected"). The server printed no statistics,
  and its CPU time could not be read at the end. GPU utilisation inside the window was 98%,
  with 27 GB of GPU memory in use.
- **RocksDB, N = 1:** normal.
- **service-fair, N = 12:** the server disappeared before the window. Its resident memory had
  reached 25 GB within a minute of starting, and malphite reported 568 MB free. 342
  compactions fell back to the CPU. As compaction fell behind, the databases outgrew pyke's
  94 GB `/dev/shm`: 9 of the 12 exited with "No space left on device" and 1 was killed
  (exit 137). The registered space check (12 copies of the 4.67 GB database plus 25%) did
  not allow for that growth.
- **Diagnosis:** the cause is host memory, not the GPU. The RDMA transport's buffer pool
  (`src/remote/transport_rdma.cpp`, `Pool`) rounds each buffer up to a power of two, registers
  (pins) it, and keeps it on a free list that is never trimmed. Each database opens 4
  connections, so 12 databases hold up to 48 pinned request and reply buffers of up to 1 GiB
  each, against malphite's 95 GB. The clients use the same pool on pyke. M2 at N = 8 stayed
  under the limit in all 6 runs; attempt 1's first N = 8 trial did not.
- **Action:** no M5 outcome is evaluated from attempt 1. How M5 continues is recorded below
  before any further run.

**Continuation, attempt 2 (registered 2026-11-14, before any attempt-2 trial):**
- **Code change (transport only):** the RDMA buffer pool keeps only buffers of at most
  `LSM_RDMA_KEEP_MB` (default 64 MiB) for reuse; larger request and reply buffers are released
  after each call, on the server and the client. The server bounds its large request buffers
  across all connections with `LSM_RDMA_SERVER_BUDGET_MB`: a connection waits for room before
  accepting a large request, which holds its client back. M5 uses 32768 (malphite has 95 GB;
  the 4 engines pin about 12 GB when the server starts). Small requests and replies are
  unchanged.
- **Builds:** `build/zyra-rdma` and `build/zyra-cuda` are rebuilt in place with this change;
  M2's binaries are kept in `build/m2-binaries`.
- **Database counts:** K = 4 at N in {1, 4, 8, 10}, RocksDB at {1, 8, 10}; K = 8 at {8, 10},
  RocksDB at {8, 10}. N = 12 is dropped. The space rule is now N times M2's peak database size
  (5.5 GB) plus 25%, plus the source copy, within pyke's 94 GB `/dev/shm`. N = 12 needs 87 GB,
  too little room for the growth seen in attempt 1; N = 10 needs 74 GB.
- **Hypotheses:** Y3 and Y4 are evaluated at N = 10 instead of 12, with the same thresholds.
  Y1, Y2, the capacity rule and the decision rules are unchanged. Y2 at N = 8 now also tests
  whether M2's result holds with the fixed transport.
- **Run:** as registered above, with `--counts 1,4,8,10 --native-counts 1,8,10 --seed-base 2000`
  (K = 4) and `--counts 8,10 --native-counts 8,10 --seed-base 2100` (K = 8), both with
  `--server-env LSM_RDMA_SERVER_BUDGET_MB=32768`. Results go to fresh files in
  `data/multiplex/m5`.
- **Before the run:** a smoke test of the rebuilt binaries (1 M keys, N = 2, budget set, in a
  separate output directory) must verify every key with no CPU fallback.
- **Smoke test result (about 13:06 EST, before the amendment was pushed at 13:07:52):** both
  databases verified all 1 M keys with no CPU fallback; the server printed its statistics
  (123 compaction jobs). The engine fingerprint (RocksDB commit and engine patch hash) is
  identical to M2's. The CUDA server was rebuilt on zyra, where the build was configured;
  malphite's default gcc 13 is newer than CUDA 12.3 accepts.
- **Launched** at 13:08:14 EST (`~/rdma-private/m5.sh`, the two commands above), after moving
  attempt 1's results file aside so none of its trials are reused.

**Attempt 2 stopped (2026-11-14, 13:24 EST; data kept in `data/multiplex/m5-attempt2`).** Four
trials completed, all in repetition 1:
- **service-fair, N = 4:** every key verified, no CPU fallback; the server's resident memory
  stayed at 17–22 GB, and it printed its statistics. Throughput was 776k writes/s per database
  (744k counting leftover compaction), against M2's 894k (876k). Attempt 1's N = 8 trial, with
  the old transport and the same GPU sampler, matched M2 (840k against 842k), so the drop
  comes from the transport change: large buffers are now registered and pinned for every call
  instead of reused.
- **service-fair, N = 10:** the server stayed up with no CPU fallback, but 8 of the 10
  databases stopped with "No space left on device" in pyke's 94 GB `/dev/shm`. The space rule
  used M2's database size after each run, which is smaller than the size during a run, when
  compaction has not caught up.
- **RocksDB, N = 10 and N = 8:** normal (387k and 416k writes/s per database).
- **GPU sampler:** a sampler loop left over from attempt 1 was still running on malphite, so
  attempt 2's GPU telemetry has about two rows per second instead of one. Both loops sampled the
  same GPU, so the utilisation figures are unaffected.
- **Action:** no M5 outcome is evaluated from attempt 2. The cleanup script
  (`~/rdma-private/m5clean.sh`) now stops sampler loops by their command line, without
  matching itself.

**Continuation, attempt 3 (registered 2026-11-14, before any attempt-3 build, check or trial):**
- **Code change (transport only), replacing attempt 2's:** each process has one RDMA
  protection domain and buffer pool per device, shared by all its connections. Request and
  reply buffers go back to the pool after every call, so any connection can reuse them, and
  idle connections hold none. `LSM_RDMA_CACHE_MB` caps the bytes the pool keeps registered
  between calls, evicting the oldest first; a cached buffer more than 4 times the size needed
  is not handed out. `LSM_RDMA_SERVER_BUDGET_MB` now counts every request buffer in use on the
  server.
- **Settings:** server `LSM_RDMA_SERVER_BUDGET_MB=32768 LSM_RDMA_CACHE_MB=16384`; each database
  `LSM_RDMA_CACHE_MB=4096`.
- **Throughput check before the run (pass rule fixed here):** one service-fair trial at N = 4
  with K = 4 and the M5 protocol, in a separate output directory. It passes if writes/s per
  database in the window is at least 97% of M2's N = 4 median (894k, so at least 867k), with
  every key verified and no CPU fallback. If it fails, M5 does not run and the result is
  recorded here.
- **Database counts:** K = 4 at N in {1, 4, 6, 8}, RocksDB at {1, 8}; K = 8 at N in {6, 8},
  RocksDB at {8}. Eight 50 M-key databases is the most that fits pyke's `/dev/shm` (attempt 2,
  N = 10).
- **Hypotheses:** Y1, Y2 and the decision rules are unchanged. Y4 is evaluated at N = 8
  (K = 8 against K = 4). Y3 is withdrawn: saturation beyond N = 8 cannot be reached on this
  testbed, and at N = 8 M2 already gives 0.84 of N = 1, so Y3 at N = 8 would not test a
  prediction. The capacity rule is applied to N in {1, 4, 6, 8}.
- **Run:** `--counts 1,4,6,8 --native-counts 1,8 --seed-base 3000` (K = 4) and
  `--counts 6,8 --native-counts 8 --seed-base 3100` (K = 8), both with
  `--server-env "LSM_RDMA_SERVER_BUDGET_MB=32768 LSM_RDMA_CACHE_MB=16384"` and
  `--client-env LSM_RDMA_CACHE_MB=4096`; results go to fresh files in `data/multiplex/m5`.
- **Builds:** only `transport_rdma.cpp` was recompiled (client on pyke, CUDA server on zyra).
- **Smoke test (1 M keys, N = 2):** every key verified, no CPU fallback, server statistics
  printed.
- **Throughput check (13:30–13:40 EST, `~/rdma-out/m5-check3`): passed.** service-fair at
  N = 4 reached 870k writes/s per database in the window (863k–879k; 861k counting leftover
  compaction), against the 867k threshold, with every key verified, no CPU fallback and no
  out-of-memory re-queue. The server's resident memory stayed at about 30 GB. The same check
  ran RocksDB at N = 4: 461k per database.
- **Launched** at 13:41:08 EST (`~/rdma-private/m5.sh`); both phases exited 0 (data in
  `data/multiplex/m5`).

**Outcomes, attempt 3 (2026-11-14; `multiplex/analyze.py`, `m5_hypotheses`; 27 trials, every
database exited normally and verified all keys, 0 CPU fallbacks, 0 out-of-memory re-queues or
failures):**

| K | N | Writes/s per database, window | With leftover compaction | Share of N = 1 | Leftover (s) | GPU busy | Engines busy |
|---|---|---|---|---|---|---|---|
| RocksDB | 1 | 475k | 465k | 1.00 | 6.3 | | |
| RocksDB | 8 | 402k | 394k | 0.85 | 8.5 | | |
| 4 | 1 | 918k | 914k | 1.00 | 0.9 | 19% | 8% |
| 4 | 4 | 872k | 865k | 0.95 | 1.7 | 72% | 44% |
| 4 | 6 | 830k | 816k | 0.89 | 3.5 | 96% | 80% |
| 4 | 8 | 837k | 783k | 0.86 | 10.9 | 98% | 86% |
| 8 | 6 | 828k | 814k | 0.89 | 3.9 | 93% | 61% |
| 8 | 8 | 834k | 784k | 0.86 | 10.0 | 96% | 70% |

- **Y1 supported:** 19% GPU utilisation at N = 1 (threshold 40%).
- **Y2 supported:** at N = 8, K = 4, 783k against RocksDB's 394k writes/s per database, 1.99×
  (threshold 1.8×), with no CPU fallback. M2's result (786–788k, 2.01×) holds with the new
  transport.
- **Y3:** withdrawn before the run (see above).
- **Y4 not supported:** at N = 8, K = 8 gives 1.00× K = 4. With 6 or more databases the GPU
  itself is 93–98% busy, so extra engines have nothing to use.
- **Capacity:** by the registered rule, N = 8 for both K, the largest N tested; capacity on this
  testbed is therefore at least 8. The GPU is saturated from about N = 6, and from N = 6 to 8
  the service adds total throughput (4.98M to 6.70M writes/s in the window) mainly by deferring
  compaction: leftover compaction grows from 3.5 to 10.9 s.
- **Cost (not a hypothesis):** at N = 8, $0.258 against RocksDB's $0.246 per billion writes
  (5% more) at the RTX PRO 6000 price ($3.01/h); break-even at $2.73/h.

### Cloud: the compaction service on Kubernetes, Azure CPU track (registered 2026-11-15, before any cloud run)

Every earlier result comes from one lab cluster with RDMA. These runs deploy the shared service
on a public cloud with Kubernetes. The subscription available (Visual Studio Enterprise) cannot
create GPU VMs: every NC, NV and ND size is "NotAvailableForSubscription", an offer restriction
that quota requests do not lift. So the service runs the CPU backend (`cpu_merge`), bounded and
ordered by the same job scheduler as the GPU engines (`--engines K --scheduler P`). These runs
therefore test deployment, compaction shipped over commodity cloud TCP, isolation, elasticity
with drain, and what Kubernetes costs; GPU results stay the lab results. No absolute comparison
with the lab cluster is made (different CPUs, network and database size). A GPU track on the
Digital Research Alliance of Canada cloud will be registered separately, once its GPU is known.

- **Platform** (`infra/azure/aks.sh`, `infra/k8s`, docs/cloud.md): AKS, free control plane,
  southcentralus. Service node Standard_D16ads_v6 (16 vCPUs, 64 GB), tenant nodes
  Standard_D16ds_v6 and Standard_D16s_v6 (16 vCPUs each), system node Standard_D2as_v6[^cloud-sizes]; kubelet
  `cpuManagerPolicy: static`. Each database is a Guaranteed pod with 4 whole vCPUs (2 physical
  cores with their hyperthreads; on the lab cluster a database had 4 physical cores) and 16 GiB,
  at most 3 per tenant node, spread evenly, so N <= 6; its data is on a memory `emptyDir` (as
  `/dev/shm` on the lab cluster). The service pod has 14 whole vCPUs and 32 GiB. Image:
  `ghcr.io/saifaldin14/lsm-tree:cpu-<commit>` (Dockerfile; RocksDB built for `-march=haswell`[^cloud-march]), the
  commit recorded with every trial. Pay-as-you-go prices archived in `prices-azure.json`.
- **Protocol** (`results/cloud/cloud_campaign.py`; records in the r9 format, analysed with
  `multiplex/analyze.py`): M5 settings (`R9_FLAGS`: tuned 4-core settings, batches of 100, WAL
  off, LZ4, 128-byte values), 10 M keys per database preloaded once per slot and copied into
  memory before every trial, 30 s warm-up plus 120 s, every key verified, 3 repetitions in
  shuffled order (seed 2000 + repetition), the service restarted for every trial, clients over
  TCP with 4 connections each.
- **C0 (engines, not a hypothesis):** service-fair at N = 6 with K in {4, 7, 14}, one
  repetition each. **Rule:** C1, C2 and C4 use the smallest K whose backlog-inclusive writes/s
  per database is at least 95% of the best K's; C3 gives each of its two replicas half of it
  (rounded up).
- **C1 (capacity over cloud TCP):** service-fair at N in {1, 2, 4, 6}; RocksDB at N in {1, 4, 6}.
- **C2 (isolation, the service on its own node):** with K = 2 (deliberately contended), one
  heavy tenant (closed loop) and three light tenants (open loop at 50% of C1's service-fair
  N = 1 median writes/s in the window, rounded down to 1,000), under fair and under fifo, and one
  light tenant alone at the same rate under each policy. 3 repetitions.
- **C3 (elastic):** N = 6 databases reach the service through a Kubernetes Service
  (`infra/k8s/compaction-service.yaml`) with `LSM_REMOTE_JOBS_PER_CONNECTION=4`. Replicas of 7
  vCPUs each (two fit on the service node), `--drain-seconds 60`. One replica at the start; a
  second is added 60 s after the warm-up and one is removed at 150 s (it drains); writing stops
  at 240 s. 3 repetitions. Per-second throughput from the databases' timelines.
- **C4 (what Kubernetes costs):** C1's service-fair and RocksDB at N = 4 on plain VMs of the
  same sizes in the same region (`infra/azure/vms.sh`: the same image in Docker, each database
  pinned to 4 vCPUs, the service to 14), 3 repetitions, against C1's N = 4 on AKS.
- **Reported:** as M5 (writes/s in the window and backlog-inclusive, share of N = 1, leftover
  compaction, service input GiB/s, service cores busy, CPU fallbacks, retries, p99/p99.9), plus
  pod placement and, for C3, retries, recycled connections and refused merges per replica.
- **Cost (C5, not a hypothesis):** per billion writes, each database charged its 4/16 of its
  tenant node and 1/N of the service node, against RocksDB charged its 4/16; and the service node
  price at which the service breaks even with RocksDB.

[^cloud-sizes]: Changed from the v5 sizes (D16ads_v5, D16ds_v5, D16s_v5, B2s) on 2026-11-15, before any
    cloud run: AKS rejected them ("not allowed in your subscription in location southcentralus";
    the allowed x86 general-purpose sizes are v6 and v7). The v6 sizes keep the same roles: an AMD
    service node and two tenant nodes with the same Intel CPU, one per VM family because each
    family's quota is 20 vCPUs.

[^cloud-march]: Changed from `x86-64-v3` on 2026-11-15, before any cloud run: that level lacks
    PCLMUL, which RocksDB's CRC32C code uses, so the image did not compile. `haswell` adds PCLMUL
    and nothing the cloud hosts lack.

Hypotheses (medians over repetitions; backlog-inclusive writes/s per database unless stated):

- **Z1 (offload over cloud TCP):** at N = 1, the service gives at least 1.3x RocksDB's
  writes/s, with zero CPU fallbacks.
- **Z2 (sharing):** at N = 6, the service gives at least RocksDB's writes/s at N = 6, with zero
  CPU fallbacks in every C1 trial.
- **Z3 (isolation):** in C2 under fair, the light tenants' worst p99.9 write latency is within
  1.5x their solo value; under fifo it is not.
- **Z4 (elastic):** in every C3 repetition, zero CPU fallbacks across scale-out and the drained
  scale-in; and total writes/s in the 60 s after the second replica is ready is at least 10% above
  the 60 s before the scale-out.
- **Z5 (Kubernetes):** at N = 4, AKS is within 5% of plain VMs for both the service and RocksDB.

Decision rules: the capacity of one 14-vCPU CPU service is reported as in M5 (largest N at or
above 80% of N = 1 with zero fallbacks). If Z1 fails, the paper does not claim that offloading
compaction over commodity cloud networking helps. If Z4 fails because of fallbacks, the paper
does not claim drain-safe scaling. A trial that fails for an infrastructure reason (node lost,
image pull, quota) is rerun and reported.

### YCSB A to F at 4, 8 and 16 cores, E1 (registered 2026-11-26, before any E1 run)

The `ycsb` campaign ran A, B, F and a write-only mix on 4 cores. Reviewers of papers in this
area expect all six YCSB workloads, including scans (E) and reads of recent keys (D), and
results beyond 4 cores.

- **Run** (`system_campaign.py`, zyra's RTX A6000, data on `/dev/shm`, grid
  `configs/system/ycsb-full.json`, 3 blocks, seed 108): the `ycsb` campaign's settings
  (50 M keys, 30 s warm-up plus 90 s, one operation per write, every read checked, adaptive
  yield, the same environment), with `threads` equal to cores and `background-jobs` half the
  cores (at least 2).
  - **Workloads:** A (50% reads, 50% updates), B (95% reads), C (100% reads), D (95% reads,
    5% writes, `--distribution latest`), E (95% scans of 50 keys, 5% updates), F (50%
    read-modify-write). A, B, C, E and F with uniform and Zipfian keys; D with "latest" only.
  - **Cells:** 4 cores for C, D and E (A, B and F are archived); 8 and 16 cores for all six.
    54 cells, both designs, 162 runs.
  - Command: `python3 results/system_campaign.py OUT --golden GOLDEN --grid
    configs/system/ycsb-full.json --blocks 3 --seed 108`.
- **Reported:** operations/s, p50/p99 read latency (scans for E), CPU per operation and write
  stalls, both designs, every cell; ratios paired within blocks.

Hypotheses (medians over blocks):

- **Y-E1a (no harm to reads):** for B, C, D and E at every core count, our operations/s is
  at least 0.95× RocksDB's and our p99 read latency at most 1.10× RocksDB's.
- **Y-E1b (write-heavy gain persists with more cores):** for A and F, uniform keys, our
  operations/s is at least 1.2× RocksDB's at 8 and at 16 cores.
- **Y-E1c (scans):** E's p99 scan latency is at most 1.10× RocksDB's. (GPU-built blocks use
  RocksDB's block size and restart interval, so scans should cost the same.)
- **Outcome (written 2026-12-08, after the runs; data `data/campaigns/ycsb-full.jsonl`, copied
  from zyra `/tmp/sa29ali/campaigns/ycsb-full`, md5 77a5e2b07854fec4b9c3976c17501803).** All 162
  runs exited normally and verified every key. Ratios are paired within blocks, medians of 3
  blocks, ingest-and-compact operations/s (the primary metric).
  - **Y-E1a: supported.** B, C, D and E: 0.99–1.36×; p99 read latency 0.94–1.05×.
  - **Y-E1b: supported.** A uniform 1.63× (8 cores) and 1.62× (16); F uniform 1.51× and 1.45×.
  - **Y-E1c: supported.** E's p99 scan latency 0.96–1.00×.
  - Not hypothesized: A and F with Zipfian keys gain 1.34–1.47×; D gains 1.14–1.36×, rising with
    cores; C and E stay within 1.00 ± 0.08; F's p99 read latency falls to 0.76–0.84×.

### Lab machines for E2 to E5 (checked 2026-11-26, before any of these runs)

- **zyra** (RTX A6000, SATA SSD): busy with E1 until it ends; nothing else runs there.
- **malphite** (10-core Xeon Silver 4210R, 20 threads; RTX PRO 6000 Blackwell; 477 GB NVMe,
  49 GB free; 92 GB memory; 47 GB `/dev/shm`): GPU idle. Another user ran 3 single-thread
  jobs at the first check and 14 an hour later, all free to run on any of the 20 threads.
  Every trial records the load it saw. Reached through rift (`ssh rift ssh malphite...`).
- **pyke** (2 × 24 cores, 186 GB, 94 GB `/dev/shm`, no GPU): idle. Its RoCE port and
  malphite's share 192.168.100.0/24 at 100 Gb/s; its other link is 1 Gb/s.
- **jax** and **nasus** (192 and 256 threads, no GPU): their RoCE ports are on
  192.168.126.0/24, which does not reach pyke or malphite (pings fail), so neither can join
  the RDMA pair.
- **Builds:** M5's binaries (`build/zyra-*`, built 2026-11-14) predate the client's retry on
  a new connection and the bound on concurrent CPU merges (both added 2026-11-15), which E4
  and E5 test. So E2 to E5 use a fresh build of the sources at the commit that adds this
  registration (unchanged since 240740c), in
  its own checkout on malphite's disk (`/tmp/sa29ali/lsm-e`; E1 keeps running from the shared
  checkout): `build/e-cuda` (CUDA and RDMA, for malphite) and `build/e-rdma` (RDMA only,
  copied to pyke), with the same CMake options as `zyra-cuda` and `zyra-rdma` except CUDA 12.8
  instead of 12.3 (12.3 does not accept malphite's gcc 13); sm_86 as before. Their sha256
  sums are kept with the data (`build/SHA256SUMS`). The hosts file (`rdma-hosts-e.json`,
  private) is M5's with `repo` set to this checkout and these two builds.
- **Driver:** runs on malphite, as rift has no port on 192.168.100.0/24. pyke deletes a
  user's files in `/dev/shm` when the user's last login ends (systemd `RemoveIPC`), so one
  login to pyke is held open for the whole campaign.
- **Smoke tests (not reported):** r10 and r11 were run once with 1 M keys, 2 databases and
  windows under a minute, with M5's binaries, to check the driver. They found two driver bugs,
  now fixed (the restarted server did not start; pyke's `/dev/shm` was cleared between
  logins); their output is discarded.
- **Order:** E4, E3, E2, then E5, one after another, as all use malphite. E5 is last because
  its CPU-pool trials may wait for other users.

### Failure of the shared service, E4 (registered 2026-11-26, before any E4 run)

The client falls back to its own CPU when the service fails (`merge_fallbacks`), but no run
has measured it. Service papers show what happens when a worker dies.

- **Run** (`rdma_campaign.py r10`, client pyke, the M5 service on malphite: `cuda_merge`, 4
  engines, fair scheduling, 4 server cores, RDMA; M5's 4-core settings `R9_FLAGS`; 50 M keys
  per database on `/dev/shm`; every key verified): 4 databases (the first 4 M5 slots), 30 s
  warm-up plus 240 s.
  - **Arms, in shuffled order in each of 3 blocks (seed 1300 + block):** `service` (no
    failure), `service-kill` (the server is killed with SIGKILL 60 s into the measurement and
    restarted on the same endpoint 60 s later), and `native` (RocksDB, 4 databases).
  - Clients use the defaults: 2 retries on a new connection, then CPU fallback; 120 s
    without progress counts as a failure.
  - Command: `python3 rdma_campaign.py --hosts rdma-hosts-e.json --experiment r10 --out
    data/rdma/e4 --instances 4 --engines 4 --duration-seconds 240 --kill-at 60 --outage 60`.
- **Reported:** per-second writes/s of every database (timelines) aligned to the kill and
  restart times; CPU fallbacks and retries; write stalls; worst p99.9 write latency; every
  database's exit code and verification.
- **Recovery time:** seconds from the restart until the 5-second moving average of the
  summed writes/s is back to 90% of its mean over measurement seconds 30 to 60.

Hypotheses (medians over blocks):

- **Y-E4a (no data lost):** in every `service-kill` trial every database exits normally and
  verifies all 50 M keys.
- **Y-E4b (degrades, does not stop):** while the server is down (measurement seconds 60 to
  120), summed writes/s is at least 0.7× that of `native` in the same seconds.
- **Y-E4c (recovers):** recovery time is at most 30 s.

If Y-E4a fails, the paper reports the failure and the fallback is called unsafe until fixed.

**Outcome (written 2026-12-09, after the runs; data `data/rdma/e4/r10-failure.jsonl`, md5
ea46017f1bee00b192eade15ac53adcc; analysis `rdma/analyze_e4.py`).** 9 trials (3 blocks), run 2026-12-08
20:43-21:32 as in "Run plan for E4". Kill at database second 90 (measurement second 60), restart 60 s
later, in every `service-kill` trial.
- **Y-E4a: not supported (1 of 3 blocks).** In blocks 2 and 3 one database (db2, then db0) stopped
  with `Corruption: duplicate block in compaction session` during a write batch and exited 1 without
  verification; the other three databases in those trials, and all four in block 1, fell back to the
  CPU (72-90 fallbacks each), exited normally and verified all 50 M keys. No failure in any `service`
  or `native` trial. The status comes from the duplicate-block check in `TransformSession::Add`
  (`src/gpu/block_transform.cpp`); whether stored data was damaged is not known, because the stopped
  databases were not verified. Per the decision rule, the paper reports the failure and calls the
  fallback unsafe until fixed.
- **Y-E4b: supported.** Summed writes/s during the outage / native in the same seconds: 1.20, 0.94,
  0.91 (median 0.94); blocks 2 and 3 count only the three databases that reported.
- **Y-E4c: supported.** Recovery 14, 19, 17 s (median 17).

### A pool of CPU cores as the service, E5 (registered 2026-11-26, before any E5 run)

Reviewers will ask why a GPU and not a pool of remote CPU cores, as in CaaS-LSM. E5 keeps
everything as in M5 and changes only what the server computes with.

- **Run** (`rdma_campaign.py r11`, client pyke, server on malphite over the same RDMA link,
  M5's 4-core database settings, 50 M keys per database, 30 s warm-up plus 120 s, every key
  verified): 8 databases (M5's first 8 slots).
  - **Arms, in shuffled order in each of 3 blocks (seed 1400 + block):** `service-gpu` (M5:
    `cuda_merge`, 4 engines, server pinned to threads 0-3); `service-cpu-4`, `-8` and `-16`
    (`cpu_merge` on 2, 4 and 8 physical cores, pinned to both threads of each core: 0-1,10-11;
    0-3,10-13; 0-7,10-17; one merge per thread); `native` (RocksDB, 8 databases).
  - 8 of malphite's 10 cores is the largest pool on the RDMA pair (see "Lab machines").
  - **Other users:** before each CPU-pool trial the driver waits, for at most 6 hours, until
    other users' busy threads on malphite are at most 20 minus the pool's threads; what it saw
    is recorded with the trial. A trial whose wait ran out is still run and reported, but left
    out of the hypothesis tests; if every block of a pool is left out, that pool is reported
    as not measured.
  - Command: `python3 rdma_campaign.py --hosts rdma-hosts-e.json --experiment r11 --out
    data/rdma/e5 --instances 8 --engines 4`.
- **Reported** (as M5, `multiplex/analyze.py`): per-database writes/s in the window and
  counted to the end of the leftover compaction ("backlog-inclusive", primary); leftover
  compaction (s); server CPU-seconds; CPU fallbacks; worst p99.9 write latency; cost per write
  at `prices.json` (a pool priced at `physical_core_hour` per physical core; the GPU arm as in
  M5).
- **Cores to match the GPU:** if no pool matches the GPU arm, the number of physical cores
  needed is extrapolated from the pools' server CPU-seconds per GiB compacted and is reported
  as an extrapolation, not a measurement.

Hypotheses (medians over blocks):

- **Y-E5a (a GPU does the work of many cores):** backlog-inclusive writes/s per database with
  the 8-core pool is below 0.95× the GPU arm's.
- **Y-E5b (cost):** at the cores needed to match the GPU (measured or extrapolated), the CPU
  pool costs more per write than the GPU service.

If Y-E5a fails, the paper says that at this load a pool of 8 cores does what the GPU does and
compares the two on cost alone.

#### TCP fallback on available hosts (registered before the fallback run)

The planned Malphite/RDMA pair could not be used. Run the same E5 workload as a separate TCP
campaign: Pyke is the database client, Zyra hosts the A6000 service, and Jax hosts the CPU
service. All remote service arms use TCP on the same private lab network; these outcomes
are reported separately from any RDMA campaign and do not support an RDMA claim.

- Keep 8 databases, 50 M keys each, the M5 4-core database settings, 30 s warm-up plus 120 s,
  3 randomized blocks, and full verification.
- Keep the GPU service at 4 engines. Run CPU pools of 2, 4, and 8 physical cores on Jax,
  using both SMT threads per core; record host load and wait for enough free worker threads.
- Record the client/GPU/CPU host models and loads, transport, service CPU time, per-database
  throughput and latency, compaction backlog, and all verification outcomes. Do not describe
  this cross-host comparison as hardware-cost matched.
- Run `python3 results/rdma/rdma_campaign.py --hosts HOSTS.json --experiment r11 --out
  results/data/rdma/e5-tcp --instances 8 --engines 4 --transport tcp --cpu-host cpu_pool
  --pools '0-1,96-97;0-3,96-99;0-7,96-103'`. Save it separately so the original preregistered
  RDMA results, if later available, remain distinct.

### Kvrocks with its compactions sent to the service, E2 (registered 2026-11-26, before any E2 run)

Every result so far uses our own benchmark. E2 runs a real key-value store with a network
protocol, Kvrocks (Redis-compatible, on RocksDB), as peers do.

- **Feasibility, checked on jax:** Kvrocks v2.17.0 pins RocksDB v11.8.1, the version we
  patch, and builds on our patched RocksDB with g++ 11. Sending its compactions to the service
  takes about 75 lines (`results/e2/kvrocks-lsm-hook.diff`): the transform is installed where
  Kvrocks builds its table options. Final hook (+140/−6 lines in 3 files, against Kvrocks
  commit 185d4221df20, our sources at 240740c, built with g++ 11.5 for Haswell and later):
  `LSM_KVROCKS_TABLE_FORMAT=lsm` gives the local arm the same table format without the
  transform, and Kvrocks prints the transform's statistics as one JSON line when stopped
  with SIGTERM. sha256: diff `5575da04…87b2`, binary `1a868336…80a4`, config `23c34680…e208`. The service cannot take every compaction as Kvrocks is
  configured by default, so the service's arm needs:
  - **lz4 instead of snappy:** snappy stops the database ("session block codec is
    unsupported").
  - **no compaction filters:** Kvrocks puts one on every column family, and a compaction with
    one stays local. Without them, expired and stale data is not cleaned up, which is
    harmless here (plain SETs, no expiry).
  - **table format 6, CRC32c checksums and binary-search data blocks** (Kvrocks uses format 5
    and hash-indexed blocks); the hook sets these.

  Even then, Kvrocks' two-level index and table-properties collectors keep the service from
  building finished blocks: it returns the merged entries and Kvrocks compresses and writes
  them. Only TCP is built into the hook, not RDMA.
- **Run** (`results/e2/e2_campaign.py` on pyke; the service on malphite, reached over TCP on
  the 100 Gb/s port; `build/e-cuda`; 3 blocks; arms shuffled with seed 1500 + block):
  - **Kvrocks:** 4 physical cores of pyke's node 0 (threads 0-3 and 48-51), data in
    `/dev/shm`, preloaded with every key of a 50 M-key space (100-byte values).
  - **Load:** `redis-benchmark` on node 1: SETs to random keys (64 connections, pipeline 16,
    8 threads), 60 s warm-up plus 300 s, then 60 s of GETs. Throughput and Kvrocks' CPU come
    from its counters between benchmark runs of 2 M requests.
  - **Check:** after leftover compaction, 1 M random keys are read back.
  - **Arms:**
    - `stock`: Kvrocks' own settings, local compaction (reference);
    - `local`: the settings the service needs, local compaction (the baseline);
    - `service`: as `local`, compactions sent to `cuda_merge` with 4 engines and 4 server cores.
- **Reported:** SETs/s, Kvrocks CPU per SET, p99 SET latency (median and worst over
  benchmark runs), GETs/s and p99, leftover compaction, CPU fallbacks and merge jobs from the
  hook, and the check.

Hypotheses (medians over blocks, `service` against `local`):

- **Y-E2a (works in a real store):** in every `service` trial the check finds every key and
  the hook reports no fallback to local compaction.
- **Y-E2b (no loss):** SETs/s is at least 0.95× `local`'s.
- **Y-E2c (CPU saved):** Kvrocks' CPU per SET is at least 1.2× lower.

`stock` against `local` shows what the required settings cost; it is reported, not tested.

**Rebuild, recorded 2026-12-15 before any E2 trial.** The worker's job format changed after the
Kvrocks binary was built (E12's cut keys, format version 4), and the E4 session-key fix changed
`compaction_batch.hpp`, so Kvrocks was rebuilt on jax against our sources at 916b2a0, with the
patched RocksDB tree's copies of our headers refreshed from the same commit (the engine patch
script is unchanged since 240740c). The hook gains one line (`merge_rocksdb.cpp` in Kvrocks'
`lsm_blocks` list, which `block_transform.cpp` now needs). sha256: diff `36bfbd6d…`
(`results/e2/kvrocks-lsm-hook.diff`), binary `41965a89…`. On pyke the new binary is
`/tmp/sa29ali/e2/bin/kvrocks`; the earlier one is kept as `bin/kvrocks-240740c`. The service runs
`build/e-cuda` in `/tmp/sa29ali/lsm-e` (2082c1a, the same job format). A smoke test (not reported)
precedes block 0.

### A dataset much larger than the cache, on NVMe, E3 (registered 2026-11-26, before any E3 run)

The headline keeps the data in memory, and the earlier NVMe runs (`data/malphite-nvme`) had
the 50 M-key database in the page cache. Peers use datasets larger than memory.

- **Why not 500 M keys (~70 GB) as planned:** no GPU host has room. malphite's NVMe has 49 GB
  free, which must hold the database while it grows, and zyra has a SATA drive.
- **Instead:** 100 M keys (about 9.3 GB, 36× the 256 MiB block cache) with direct I/O for
  reads, flushes and compaction, so reads that miss the block cache go to the drive. The golden
  copy lives in `/dev/shm`; each trial's copy is on the NVMe drive.
- **Run** (`system_campaign.py` on malphite, `build/e-cuda`, 3 blocks, seed 109): the
  tuned 8-core settings of the NVMe confirmation (`malphite-nvme/followup/n6`) with
  `records` 100 M, `use-direct-io` true, 60 s warm-up plus 300 s, every key verified.
  - **Workloads:** write-only (batches of 100, WAL off, as n6), and YCSB A, uniform keys
    (E1's 8-core settings: one operation per write, 50% reads, 4 background jobs, 8 threads,
    adaptive yield).
  - Grid `configs/system/e3-nvme-large.json`; script `results/e3_run.sh` (builds the golden
    copy, then `system_campaign.py OUT --golden /dev/shm/$USER/e3/golden-100m --grid
    e3-nvme-large.json --blocks 3 --seed 109 --scratch /tmp/$USER/e3/scratch`; rerun to resume).
- **Reported:** operations/s, CPU per operation, p99 read latency (YCSB A), write stalls,
  drive bandwidth and busy time, both designs.

Hypotheses (medians over blocks):

- **Y-E3a (no loss on the drive, CPU saved):** write-only, our writes/s is at least 0.95×
  RocksDB's and our CPU per write at least 1.3× lower.
- **Y-E3b (reads from the drive):** YCSB A, our operations/s is at least 0.95× RocksDB's and
  our p99 read latency at most 1.10× RocksDB's.

**Deviation, recorded 2026-12-15 before any E3 trial (Saif's choice).** malphite's NVMe now has 13
GB free (other users' files), too little for the trial copy. E3 instead measures the shared worker
over RDMA, with the database on pyke's system NVMe:
- **Hosts and builds:** `rdma-hosts-e.json` (builds at 2082c1a, as E12), worker on malphite, K = 4,
  fair. One database (N = 1) on pyke cores 0-3. The 100 M-key golden copy is in pyke's
  `/dev/shm/sa29ali/e3` (`--golden-scratch`); each trial's copy is in `/tmp/sa29ali/e3` on the
  system NVMe, with E10's 15 GB free-space guard. Driver options `--golden-scratch` and
  `--extra-flags` (this commit).
- **Workloads**, both with direct I/O (`use-direct-io true`) and the 256 MiB block cache, the WAL
  off, 60 s warm-up plus 300 s, every key verified:
  - *write-only:* M5's 4-core settings per design (`R9_FLAGS`);
  - *YCSB A:* E1's 4-core YCSB settings for both designs (one operation per write, 50% reads,
    uniform keys, 4 threads, 2 background jobs, adaptive yield).
- **Arms:** `native` and `service-fair`; 3 blocks each workload, arms shuffled, seed 3400 + block
  (write-only) and 3500 + block (YCSB A).
- **Hypotheses** Y-E3a and Y-E3b unchanged, with "our" meaning the shared worker. Reported with
  `multiplex/analyze_e3.py`, including the device's busy fraction and read MiB/s.

**Outcome (written 2026-12-16; data `data/rdma/e3/`: e3-write.jsonl md5
a8e84b0a4b4431de526626925b4bc5dc, e3-ycsb.jsonl 0e1630b677b0e712288f644fb815ad00;
`multiplex/analyze_e3.py`).** 12 trials, 100 M keys, every key verified, no fallbacks, no guard event.
- **Y-E3a: supported.** Write-only: 840k against 467k drain-inclusive writes/s (1.80x), CPU per
  write 3.32 against 7.70 us (2.32x less); the drive was 68% against 41% busy.
- **Y-E3b: supported.** YCSB A: 55k against 56k operations/s (0.985x), p99 read latency 0.34 against
  0.36 ms (0.955x), CPU per operation 12.0 against 14.4 us.


### Energy counted to the end of leftover compaction, E6 (registered 2026-11-26, analysis only)

The measured window ends while compaction is still pending, which flatters whichever design
leaves more of it. Every archived single-database trial also integrated RAPL package and DRAM
energy and the GPU's board power from the first operation to the end of that leftover
compaction (`energy_joules_end_to_end`, with all operations in `ingest_and_compact.ops`).
These have not been analysed.

- **Analysis** (`energy_e2e.py`, no new runs): energy per operation, end to end, ours (`full`)
  against RocksDB (`native`), paired within block and cell, in `v3-headline` and
  `v3-headline-more` (the headline, 4/8/16 cores) and in the `main`, `equal-cost`, `ycsb`,
  `contention`, `prior-lz4`, `prior-zstd`, `prior-none` and `prior-equal-cost` campaigns.
  `read-tradeoff` is left out because its two designs use different settings.
- **Two accountings, both reported:** (i) the same machine, everything measured, including
  the idle GPU during RocksDB's runs; (ii) RocksDB on a machine without a GPU, so its GPU
  energy is left out. (ii) is the primary measure, because it is the less favourable to us.
- **Not counted:** fans, power supply and drive, which RAPL and the GPU sensor do not see.

Hypotheses (medians over blocks, headline):

- **Y-E6a:** under (ii), ours uses at most as much energy per write as RocksDB at 4, 8 and
  16 cores.
- **Y-E6b:** under (i), ours uses less energy per write than RocksDB at 4, 8 and 16 cores.

Whatever the result, the paper states energy under both accountings and drops "no energy
claim" only if Y-E6a holds.

**Outcome (2026-11-26; `energy_e2e.py`, `data/energy-e2e`).** Neither hypothesis holds.
Headline energy per write, ours / RocksDB, medians over 5 blocks:

| Cores | (ii) RocksDB without a GPU (primary) | (i) same machine |
|---|---|---|
| 4 | 1.03× (1.03–1.06) | 0.91× |
| 8 | 1.20× (1.20–1.21) | 1.06× |
| 16 | 1.16× (1.16–1.18) | 1.03× |

- **Y-E6a: not supported** (ours uses 3–20% more).
- **Y-E6b: not supported** (only 4 cores is below 1).
- **Where ours saves energy under (ii):** where RocksDB is short of CPU for compaction:
  - 2 background jobs on 4 cores with batched writes: 0.46× (LZ4), 0.37× (zstd);
  - CPU contention: 0.60–0.77×;
  - YCSB uniform writes: 0.77×.
- **Where it costs energy:** with 4 jobs and single writes, 1.16×; against RocksDB on 2× or
  4× the cores (equal cost), 1.65–1.80×.

The script's first version paired every trial of a cell with every other within a block,
mixing the two background-job settings; it was fixed to pair matching settings (jobs per core)
before these numbers were recorded. The headline has one trial per cell and was not affected.

## Real SATA with synchronous WAL writes (registered before these runs)

The existing SATA campaign disabled WAL, so it did not measure the storage-bound write path
with durable WAL writes. Run native RocksDB and full GPU offload on Zyra's local Micron 5200
SATA device using the direct-I/O table path, with the database and trial copies on that device.
Use 50 M keys, 128-byte values, LZ4, batched writes of 100, 4 client cores, verification on,
120 s warm-up, 300 s measurement, and 3 randomized paired blocks (seed 1601). WAL stays enabled and
`WriteOptions::sync` is enabled for every write batch in both arms. Record `wal_syncs` and
`sync_writes` in every result; a trial cannot support this experiment unless both confirm
synchronous WAL writes and correctness passes. Report window and backlog-inclusive throughput,
p99 write latency, CPU/energy, write amplification, and the loss/gain relative to native. This
is a bounded 4-core storage-path comparison, not a claim that the SATA device is saturated.
The exact grid is `configs/system/sata-sync-wal.json`; raw campaigns are archived separately.

## NVMe L0-trigger pilot (registered 2026-11-30, before these runs)

Does a higher L0 trigger alone reduce GPU write amplification and improve NVMe
throughput, and what happens to point-read latency under mixed load? This pilot
is separate from WA-2 in [the write-amplification analysis](WRITE-AMPLIFICATION.md):
it does not scale the base level or stall limits with the trigger.

- **Run:** [`nvme-l0-pilot.json`](../configs/system/nvme-l0-pilot.json), two
  randomized complete blocks, seed 131. Malphite's buffered NVMe, RTX PRO 6000
  Blackwell, eight physical cores, the verified N6 50M-key golden database,
  128-byte values, LZ4, and WAL off. Each trial warms up for 30 s, measures for
  120 s, drains compaction and verifies every key. Use the same nonportable
  RocksDB/CUDA binary for both designs. Record its hash and the frozen schedule.
- **Arms:** Native RocksDB and full GPU offload, each at L0 trigger 4 and 16,
  under write-only batches of 100 or a closed-loop uniform 50% point-read /
  50% single-update mix. Within each design and workload, only the L0 trigger
  changes: the base-level target stays at 256 MiB, the slowdown threshold at
  20 L0 files, and the stop threshold at 36. The write-only arms retain N6's
  per-design subcompaction settings.
- **Readout:** Report each block's trigger-16/trigger-4 ratios within design and
  workload. For the write-only arms, examine drain-inclusive write
  amplification and throughput first, then window metrics, stall fraction,
  mean window L0 depth and device write rate. For the mixed arms, report p99
  and p99.9 point-read latency alongside achieved throughput and write
  amplification. Verify realized settings, key counts and GPU work; retain
  failed trials or trials without GPU compactions with their status.
- **Interpretation:** Two blocks provide a directional pilot, not a
  confirmation or a confidence interval. Closed-loop latency is measured at
  each arm's achieved load, not a matched offered rate. This does not test
  an adaptive controller or an L0 trigger of 24.

### Outcomes (2026-11-30; two-block pilot)

All 16 scheduled trials exited successfully and verified all 50 M keys.
Every GPU arm recorded GPU-built compaction jobs (109–480); native arms did
not use the GPU. The archived results, frozen schedule, binary hash, host
metadata, and telemetry are in
[`data/malphite-nvme/l0-pilot-20261130/`](data/malphite-nvme/l0-pilot-20261130/).
The table gives paired trigger-16 / trigger-4 ratios for blocks 0 and 1:

| Design, workload | Drain-inclusive ops/s | Drain WA | Read p99 | Read p99.9 |
|---|---:|---:|---:|---:|
| Native, write-only | 0.93, 0.89 | 1.06, 1.24 | — | — |
| Full GPU, write-only | 1.06, 1.18 | 0.90, 0.94 | — | — |
| Native, uniform 50/50 | 1.02, 1.07 | 0.88, 0.84 | 1.07, 1.07 | 0.97, 0.93 |
| Full GPU, uniform 50/50 | 1.00, 1.00 | 0.83, 0.86 | 1.04, 1.04 | 0.91, 1.00 |

Raising the GPU trigger lowered write amplification in both workloads. The
write-only throughput gain was positive in both blocks, while mixed-workload
throughput was essentially unchanged; mixed-workload p99 read latency rose
about 4%. Native mixed-workload results also show lower write amplification,
with little change in throughput or p99 reads. Native write-only results do
not support a general benefit from trigger 16: throughput fell and WA rose in
both blocks. With only two blocks, these are directional observations, not
statistically conclusive effects. In particular, this fixed-base-size pilot
does not validate the trigger-plus-level-sizing policy in WA-2.

## Equal-cost RocksDB CPU pool over RDMA, E9 (registered 2026-12-08, before any E9 work)

The paper compares the shared GPU worker over RDMA with local RocksDB on the same client
cores. A reviewer's first alternative is a pool of remote CPU cores running RocksDB's own
compaction code, as in CaaS-LSM. E5 registered a CPU pool, but its backend is `cpu_merge`, our
reference merge, which is about twice as slow per core as RocksDB's compaction (FULL-RESULTS
§10), so it is not a fair CPU baseline. E9 replaces it with a CPU backend that runs RocksDB's
compaction code and compares the two at equal hourly cost.

- **Prerequisite 1, a tuned CPU backend (`rocksdb_merge`).** A new `lsm_compaction_server
  --backend rocksdb_merge` serves the same request and reply as `cuda_merge`. For each request it
  decodes the input blocks with RocksDB's block reader and decompression, merges the runs with
  RocksDB's merging iterator and `CompactionIterator` (the request's snapshots, and the
  output-level and deeper-file key ranges for tombstones), builds data blocks with RocksDB's
  `BlockBuilder`, compresses them with RocksDB's codec at the column family's level, computes
  block checksums, and returns the blocks, boundary keys and filter hashes. `--engines K` sets the
  number of concurrent merges; each merge runs on one thread. Gates, all required before any E9
  trial, recorded in this file:
  1. **Correct:** every case of `tests/remote_compaction_test.sh` (snapshots, deletes, ZSTD,
     no compression, large values, TTL, parallel subcompactions) matches native RocksDB.
  2. **Tuned:** for each r7-direct workload (128-byte LZ4, 32-byte LZ4, 128-byte ZSTD), the
     server's CPU-seconds per GiB of input are within 15% of native RocksDB's compaction-thread
     CPU-seconds per GiB for the same compaction on the same host. If not, E9 is not run and the
     paper keeps its present wording.
  3. **Scales:** with K merges on K physical cores, input GiB/s is at least 0.8·K times one
     merge's, for K in {1, 4, 8}.
- **Prerequisite 2, hardware.** The equal-cost pool is the GPU arm's hourly price at
  `prices.json` rates: $3.0061 (GPU) + 4 × $0.08925 (worker cores) = $3.363/h, or 37 physical
  cores; the pool arm uses 36 (the largest even count not above it). Only pyke and malphite share
  the 192.168.100.0/24 RoCE fabric, and malphite has 10 cores.
  - **Preferred:** a host with at least 36 free physical cores joins 192.168.100.0/24 (for
    example jax, if its RoCE port is moved; a lab-administrator request). Databases run on
    pyke exactly as in M5.
  - **Fallback, registered now:** if no such host is available by 2027-01-15, the pool runs on
    pyke's NUMA node 1 (24 physical cores) and 4 databases run on pyke's node 0, connected
    through the NIC over RDMA. All arms then use N = 4, and the GPU arm keeps the worker on
    malphite. Pools above 24 cores are extrapolated (below) and reported as extrapolations.
- **Driver change (prerequisite 3):** `rdma_campaign.py r11` gains a `--cpu-backend` option
  (default `cpu_merge`, so earlier commands are unchanged); `--cpu-host` and `--pools` already
  exist. Smoke-tested with 1 M keys before block 0; the smoke output is not reported.
- **Run** (`rdma_campaign.py r11 --cpu-backend rocksdb_merge --cpu-host ... --pools ...`; M5's 4-core database
  settings, 50 M keys per database, 30 s warm-up plus 120 s, drain, every key verified; 3 blocks,
  arms shuffled within each block, seed 1900 + block):
  - `native`: RocksDB on the database cores.
  - `service-gpu`: M5's worker, `cuda_merge`, K = 4, fair.
  - `service-rocksdb-P`: `rocksdb_merge` on P physical cores, one merge per core, fair, with
    P in {8, 16, 36} (preferred) or {8, 16, 24} (fallback).
  - N = 8 databases (preferred) or N = 4 (fallback). Every arm uses 4 connections per database
    and the same client binary.
- **Reported** (`multiplex/analyze.py`, as M5): per-database writes/s in the window and
  drain-inclusive (primary); longest drain; client CPU per write; server CPU-seconds and input
  GiB/s; worst p99.9 write latency; CPU fallbacks; cost per billion writes by Equation 1, a pool
  priced at P × $0.08925/h in place of the GPU and worker cores.
- **Cores to match the GPU.** If no measured pool matches the GPU arm's drain-inclusive rate,
  the matching core count is extrapolated from the pools' measured input GiB/s per core (the
  largest pool's), assuming linear scaling, and labelled as an extrapolation in the paper.

Hypotheses (medians over blocks):

- **Y-E9a (equal cost):** the GPU arm's drain-inclusive writes/s per database is at least
  1.15× the 36-core pool's (preferred), or at least 1.15× the linear extrapolation of the 24-core
  pool to 36 cores (fallback, reported as an extrapolation).
- **Y-E9b (cheaper per write):** the pool that matches the GPU arm's drain-inclusive rate
  (measured or extrapolated) costs more per billion writes than the GPU arm.
- **Prediction, not evidence:** at 0.0945 GiB/s per RocksDB core (FULL-RESULTS §2), the GPU
  arm's 4.30 GiB/s at N = 8 needs about 46 cores ($4.1/h), above the GPU arm's $3.363/h.

**Decision rule.** If Y-E9a fails, the paper states that at equal cost a RocksDB CPU pool
matches the shared GPU, and argues only from client CPU, latency and rack space. If Y-E9b fails,
the cost claim for the shared GPU is withdrawn. Every arm is reported whatever the outcome.

**Prerequisite gates (2026-12-15, before any E9 trial).** Backend `rocksdb_merge` (commit e8f1ff1,
plus the grandparent-boundary cuts of E12 added in the commit that records these gates), built
from one source tree for Linux: `build/e-cuda` on malphite (gate 1) and `build/e-rdma` copied to
pyke (gates 2 and 3; server md5 3ddfded933a9771891d289e3b59eb652, bench a7f174cde8d55aca823bbef205a4dc36,
`lsm_rpc_bench` 2cd8637ee47ee88697a0fcc1e1a67372). Script `rdma/e9_gates.sh`; pyke's node 1, the
fallback pool's node (server on core 28, benchmark on 24-27, replay clients on 40-47; pyke's load
average was 1.1 from other users).
1. **Correct: passed.** On malphite (Linux) and macOS, `remote.compaction.rocksdb_merge.tcp` and
   `.unix` pass: every case matches native RocksDB, including the grandparent-cut case (18 L2
   overlaps, as native). One earlier macOS run of the drain case (`e9-scratch/drain3`, before
   the TCP client treated a reply cut after its length as a lost connection) failed with "bad
   remote merge reply"; it did not recur in 30 repeats on Linux, 30 on macOS, or 40 on Linux
   with that client check removed, so its cause is not established.
2. **Tuned: not passed.** Server CPU-seconds per GiB of input over native RocksDB's
   compaction-thread CPU-seconds per GiB (4 repetitions each, same input):

   | Workload | Native | `rocksdb_merge` server | Ratio (bar 1.15) |
   |---|---|---|---|
   | 128 B, LZ4 | 5.65 | 7.29 | 1.29 |
   | 32 B, LZ4 | 8.99 | 11.34 | 1.26 |
   | 128 B, ZSTD | 11.45 | 16.04 | 1.40 |

   A profile (perf, 128 B LZ4) shows the same RocksDB merge, block building and compression
   code in both; the server's extra CPU is in serving a remote request: copying the reply into
   the transport (4.7% of server samples), page faults on each request's freshly allocated
   output buffers (about 5%, including the kernel's memory-cgroup accounting), and system
   time (15% of server CPU). The GPU worker pays the same per-request costs. ZSTD compresses at
   the same level in both (`ZSTD_compressBlock_doubleFast`).
3. **Scales: passed.** Replaying 17 recorded 128 B LZ4 requests with 2K clients for 30 s, 3
   repetitions: K = 1, 0.213-0.215 GiB/s; K = 4, 0.774-0.789 (3.6x; bar 3.2x); K = 8,
   1.497-1.524 (7.0x; bar 6.4x).

Per the registered rule, E9 is not run on these gates; any change to the backend or to the gate's
definition will be recorded here before a further gate run.

**Amendment to gate 2 and run plan (2026-12-15, after the gate results above, before any E9
trial; Saif's instruction to make E9 work).** Two changes, both made after seeing gate 2 fail:
- **Backend tuning.** Output buffers are reused across requests (`BufferPool` in
  `src/gpu/merge_rocksdb.cpp`; `LSM_ROCKSDB_MERGE_POOL=0` disables it). A partial rerun on pyke
  (128 B LZ4 only, while other users' jobs raised the load) gave native 6.13 and server 7.18
  CPU-s/GiB (1.17x).
- **Gate 2 redefined.** The gate exists to check that the pool runs RocksDB's compaction code as
  efficiently as native RocksDB. The server now reports `merge_thread_cpu_ns`, the CPU of the
  threads inside each merge call (decoding, merging, block building, compression), which
  excludes the transport and reply copy that every remote worker, the GPU worker included,
  pays and that E9 measures end to end. Gate 2 passes if merge-thread CPU-s/GiB is within 15% of
  native's compaction-thread CPU-s/GiB for all three workloads; whole-process CPU is reported
  next to it. On macOS (128 B LZ4, 4 M keys, 4 repetitions; not the gate) the merge threads used
  1.06x native's CPU per GiB and the whole server process 1.16x. The gate is rerun on pyke's
  node 1 after E13 ends, with `GATES="2 3"`; if it fails, E9 is not run.
- **Builds.** The pool's job format includes E12's cut keys, so every arm uses one source tree
  (the commit recording this amendment): `build/e-rdma` for the databases and the pool on pyke
  (`/tmp/sa29ali/lsm-e9`), `build/e-cuda` for the GPU worker on malphite. The GPU arm therefore
  runs the current worker code (aligned cuts on), not M5's November binary.
- **Driver.** `r11` gains `--server-env`/`--client-env` (applied to every service arm; E9 uses M5's
  `LSM_RDMA_SERVER_BUDGET_MB=32768 LSM_RDMA_CACHE_MB=16384` and `LSM_RDMA_CACHE_MB=4096`) and now
  honours `--seed-base` (E5's default 1400 is kept when it is not given).
- **Run (registered fallback).** Hosts file `rdma-hosts-e9.json`: databases on pyke node 0 only
  (slots 0-3, 4-7, 8-11, 12-15), pool host pyke node 1 over RDMA (`rdma://192.168.100.103`),
  GPU worker on malphite. `--experiment r11 --instances 4 --engines 4 --cpu-backend rocksdb_merge
  --cpu-host cpu_pool --pools "24-31;24-39;24-47" --seed-base 1899 --repetitions 3`, M5's
  settings (50 M keys, 30 s plus 120 s), into `/tmp/sa29ali/runs/e9`, archived to
  `data/rdma/e9`. Smoke test first with 1 M keys (not reported).

**Gate rerun with the amended gate 2 (2026-12-16 00:02, `data/rdma/e9-gates/`, e9_gates3.out md5
dccfe12c0ba74f333c8b7e5c9d84ac26; server built at 916b2a0, `build/e-rdma` md5 a864b606...).**
Merge-thread CPU-s/GiB over native's compaction-thread CPU-s/GiB (whole server process in
brackets): 128 B LZ4 0.98 (1.08), 32 B LZ4 1.04 (1.12), 128 B ZSTD 1.31 (1.37). Gate 3 passed
(K = 1, 4, 8: 0.231, 0.855, 1.639 GiB/s; 3.7x and 7.1x). **Gate 2 failed on ZSTD**, so per the
rule E9 was not run (the queue skipped it). With ZSTD the excess is inside RocksDB's own merge and
compression code on the server, not in the transport; its cause is not established.

**Amendment and run plan (2026-12-18, after the gate results above, before any E9 trial).**
- **Codec scope.** E9's run uses M5's database settings, which are LZ4 only. Gate 2 passed for both
  LZ4 workloads (0.98 and 1.04) and failed only for ZSTD (1.31), a codec E9 does not run. The rule
  "if gate 2 fails, E9 is not run" is narrowed to the codec E9 runs. This change is made after
  seeing the ZSTD failure. A pool that spends more CPU per GiB than native RocksDB can only make the
  GPU arm look better, so the narrowing cannot favour the GPU. The ZSTD excess stays reported and
  unexplained.
- **Builds.** Every arm runs commit f5e4af7, the build of E16, E17 and E19: databases and pool
  server from `/tmp/sa29ali/lsm-e16/build/e-rdma` on pyke, GPU worker from
  `/tmp/sa29ali/lsm-e16/build/e-cuda` on malphite (sha256 162bcb09...ca13; it includes the direct
  upload of f5e4af7). On pyke, md5: `lsm_compaction_server` 92c4075b9a23a9adfb0cbac51b7cbc67,
  `lsm_compaction_bench` faa487ecb2b2dc36c3b8ee419bb2897c, `lsm_rpc_bench`
  a5774d0071786b263573c10c7daaea42, `lsm_system_bench` f8599040e324ac81e7c746f1e8ac8279 (the E16
  and E19 binary). Gates 2 (LZ4 workloads, merge-thread definition; the script also runs ZSTD,
  reported but not a gate) and 3 are rerun on this build on pyke's node 1 before any trial; if
  either fails, E9 is not run and the result is recorded here.
- **Run.** The registered fallback with the hosts file `rdma-hosts-e9b.json` (`rdma-hosts-e9.json`
  with repo `/tmp/sa29ali/lsm-e16`): `--experiment r11 --instances 4 --engines 4 --cpu-backend
  rocksdb_merge --cpu-host cpu_pool --pools "24-31;24-39;24-47" --seed-base 1899 --repetitions 3
  --server-env "LSM_RDMA_SERVER_BUDGET_MB=32768 LSM_RDMA_CACHE_MB=16384" --client-env
  LSM_RDMA_CACHE_MB=4096`, M5's settings (50 M keys, LZ4, WAL off, 30 s plus 120 s, drain, every
  key verified), into `/tmp/sa29ali/runs/e9`, archived to `data/rdma/e9`. Smoke test first with
  1 M keys (not reported), checked by `smoke_ok.py`. Script `rdma/queue/e9_chain.sh`.
- **Revised prediction, not evidence.** Gate 3 measured about 0.21 GiB/s of input per pool core,
  scaling 7.0-7.1x at 8 cores: about twice the 0.0945 GiB/s per core behind the registered
  prediction. At that rate, four databases' compaction input (about 2.95 GiB/s at N = 4 in M5)
  needs about 14 pool cores, and the GPU worker's M5 capacity (4.30 GiB/s) about 21. We expect the
  16- and 24-core pools to keep up with the databases about as well as the GPU arm, so Y-E9a fails,
  and a matching pool of about 16 cores ($1.43/h) to cost less than the GPU arm ($3.363/h), so
  Y-E9b fails. The decision rule above stands.

**Gate rerun on f5e4af7 (2026-12-18 11:54-12:20, pyke node 1, load average below 0.1;
`data/rdma/e9-gates/e9_gates4.out` md5 95cd0ca4778290ab2f1ac6765ec0b637).** Gate 2, merge-thread
CPU-s/GiB over native's compaction-thread CPU-s/GiB (whole server process in brackets), 4
repetitions each, no fallbacks: 128 B LZ4 1.00 (1.10), 32 B LZ4 1.05 (1.12): **passed** for both
LZ4 workloads. 128 B ZSTD 1.34 (1.39), reported, not a gate under the amendment. Gate 3, 17
recorded 128 B LZ4 requests, 3 repetitions: K = 1, 0.223-0.224 GiB/s; K = 4, 0.830-0.836 (3.7x;
bar 3.2x); K = 8, 1.573-1.606 (7.1x; bar 6.4x): **passed**. E9 runs.

**Outcome (written 2026-12-18, after the runs; data `data/rdma/e9/r11-cpu-pool.jsonl` md5
56ed715727f04311d5c8d138246be616, with the smoke file and `e9_chain.log`; `multiplex/analyze_e9.py`).**
Smoke test passed; 15 trials, 12:16-13:12, every database exited normally and verified every key, no
CPU fallbacks. N = 4, medians over 3 blocks, per database:

| Arm | Drain-inclusive writes/s | Window | $/B writes | Client CPU/write | Slowest p99.9 | Longest drain | Worker cores busy | Worker input |
|---|---|---|---|---|---|---|---|---|
| native | 389k | 389k | 0.255 | 9.74 us | 11.5 ms | 8.0 s | - | - |
| GPU worker | 786k | 792k | 0.423 | 4.11 us | 8.9 ms | 1.7 s | 0.78 | 2.41 GiB/s |
| pool, 8 cores | 744k | 870k | 0.200 | 3.64 us | 10.5 ms | 25.5 s | 7.69 | 1.50 GiB/s |
| pool, 16 cores | 784k | 834k | 0.253 | 3.86 us | 7.6 ms | 11.9 s | 10.46 | 1.96 GiB/s |
| pool, 24 cores | 787k | 832k | 0.315 | 3.85 us | 7.9 ms | 11.5 s | 10.47 | 1.95 GiB/s |

- **Y-E9a: not supported.** GPU arm 786k against the 24-core pool's 787k extrapolated to 36 cores
  (1,181k): 0.67 (bar 1.15). Measured, the 16- and 24-core pools matched the GPU arm (0.997x and
  1.001x).
- **Y-E9b: not supported.** The smallest measured pool that matches the GPU arm's rate, 24 cores,
  costs $0.315 per billion writes against the GPU arm's $0.423 (0.74x); the 16-core pool, at 0.997x
  the rate, costs $0.253 (0.60x).
- Not hypothesized: the 8-core pool wrote 0.95x the GPU arm's rate at $0.200, 0.78x native's cost
  per write, but deferred compaction (longest drain 25.5 s against 1.7 s for the GPU arm). The
  pools used 10.5 busy cores to serve four databases, the GPU worker 0.78 cores and the GPU. Client
  CPU per write and p99.9 were similar across all offload arms.
- Per the decision rule, the paper states that at equal cost a pool of remote CPU cores running
  RocksDB's own compaction code matches the shared GPU, withdraws the cost claim for the shared
  GPU against such a pool, and argues for the GPU from what remains measured: rack space (0.78
  worker cores and one GPU against 10.5 pool cores) and compaction kept current (1.7 s against
  11.5-25.5 s of leftover compaction).


## Sharing one GPU across databases on durable storage, E10 (registered 2026-12-08, before any E10 run)

Every multi-database result keeps data in memory with the WAL off. On a single NVMe database,
offload matched native peak throughput (N6, 1.02×) but kept p99 write latency at 17 ms against
503 ms at the same offered rate (N5, two runs). E10 asks whether sharing one GPU still helps when
every database writes to a drive with its WAL on, and measures it the way production hosts run:
at a fixed load below the drive's limit as well as at peak.

- **Feasibility gate (before any trial; recorded here).** The client host must have a local
  NVMe or SATA SSD on which: free space is at least N_max × (peak database size during a run,
  measured in calibration) × 1.25 plus the golden copy; `fio` sequential-write and 50/50
  read/write bandwidth are recorded; the drive model and its rated endurance (TBW) are recorded.
  If pyke has no such drive, the run waits for one (an added drive or another client host on
  192.168.100.0/24); E10 is not run on `/dev/shm` under any circumstances.
- **Setup.** M5's client, worker and 4-core database settings, except: every database's files
  and WAL on the client drive; WAL enabled without a sync per write (RocksDB's default
  durability); buffered I/O for both designs (the same I/O path); 60 s warm-up plus 300 s
  window, then drain and full verification; the page cache is dropped before each trial where
  the account allows it, and whether it was is recorded. Keys per database: 50 M if the space
  gate allows, else 20 M, fixed before the first trial.
- **Driver change (prerequisite).** `rdma_campaign.py r9` gains options for the database
  directory on the client drive, the WAL setting, the level-0 trigger, and a per-database
  offered rate (the system benchmark already supports `--rate`). Smoke-tested with 1 M keys
  before block 0; the smoke output is not reported.
- **Database counts.** N in {1, 4, 8}. If the space gate allows only fewer, N in {1, 2, 4},
  fixed before the first trial.
- **Arms** (3 blocks, arms and N shuffled within each block, seed 2100 + block):
  - `native`: RocksDB with its tuned 4-core settings.
  - `service-gpu`: M5's worker, K = 4, fair.
  - `service-gpu-l0`: as `service-gpu`, with the databases' level-0 compaction trigger raised
    from 4 to 16 (the 2026-11-30 pilot's setting; base-level target and stall limits unchanged).
- **Two load modes per arm and N.**
  - *Closed loop:* clients write as fast as they can (drain-inclusive writes/s per database).
  - *Fixed load:* each database is offered 70% of native's closed-loop drain-inclusive rate per
    database at the same N, measured in a calibration block (not reported) and frozen in
    `grid.json` before block 0. Latency counts from each write's scheduled time.
- **Reported** for every trial: drain-inclusive and window writes/s; client CPU per write; p99 and
  p99.9 write latency (worst database); drain-inclusive write amplification; device write MB/s,
  IOPS and busy time from `iostat`; stall fraction; CPU fallbacks; verification.

Hypotheses (medians over blocks, N = 8 or the largest N run):

- **Y-E10a (CPU):** closed-loop client CPU per write with `service-gpu` is at most 0.6× native's.
- **Y-E10b (latency at fixed load):** fixed-load p99 write latency of the worst database with
  `service-gpu` is at most 0.5× native's.
- **Y-E10c (no throughput loss):** closed-loop drain-inclusive writes/s per database with
  `service-gpu` is at least 0.95× native's.
- **Y-E10d (write amplification):** `service-gpu-l0`'s drain-inclusive write amplification is at
  most 0.9× `service-gpu`'s.
- **Prediction, not evidence:** with 8 databases on one drive, closed-loop throughput is limited
  by the drive for both designs, so Y-E10c is expected to hold narrowly or fail; Y-E10a and
  Y-E10b carry the result.

**Decision rule.** The paper reports E10 whatever the outcome. If Y-E10c fails, the paper states
that on a shared drive, sharing the GPU lowers throughput; if Y-E10b fails, the latency claim is
limited to a single database (N5).

**Deviation, recorded 2026-12-08 before any E10 work (Saif's decision).** No dedicated drive is
available on pyke. E10 uses pyke's system NVMe (Intel SSDPELKX010T8, 931.5 GB, ext4 `/`, shared
with the operating system and other users; 42 GB free when checked) with: 20 M keys per database;
N in {1, 2, 4}; trial databases under `/tmp/sa29ali/e10` on that drive; a guard that checks free
space on `/` before each trial and every 10 s during it and aborts the trial (recorded as aborted,
not as a result) if it falls below 15 GB; every trial copy deleted after its trial. The page cache
cannot be dropped without root; this is recorded with each trial. Because the drive is shared, the
host's load and the drive's background I/O before each trial are recorded, and the results are
reported as measured on a shared system drive. The hypotheses are evaluated at N = 4.

**Smoke tests (2026-12-08, not reported).** The driver options (`--db-scratch`, `--wal`,
`--l0-triggers`, `--min-free-gb`) ran once on pyke's system drive with 1 M keys and N = 2 (native,
`service-gpu`, `service-gpu-l0`): every key verified, the WAL was on, the level-0 trigger applied
only to its arm, and the trial copies were deleted. With the guard set above the free space, both
trials were refused and recorded with the guard's reason; the first version raised instead, and was
fixed before this note. A local test with a stand-in `df` confirmed that the guard stops a running
trial within 10 s and records it.

**Outcome (written 2026-12-09, after the runs; data `data/multiplex/e10/`: e10-closed.jsonl md5
c02c270735555138cbc5c6b2d86d8b67, e10-fixed.jsonl md5 5154ece5c99d9feb8e98eb1be164faef, rates
`e10-rates.json` from the unreported calibration: 382k, 366k, 305k writes/s per database at N = 1, 2, 4;
analysis `multiplex/analyze_e10.py`).** 54 reported trials (27 closed loop, 27 fixed load), 3 blocks
each, all verified, no CPU fallbacks, no guard event. At N = 4 (medians over blocks):
- **Y-E10a: not supported.** Closed-loop client CPU per write, shared/native = 3.76/6.05 = 0.62 (bar 0.6).
- **Y-E10b: supported.** Fixed-load worst p99, shared/native = 109.1/251.7 ms = 0.43 (p99.9 209.7 vs
  419.4 ms).
- **Y-E10c: not supported.** Closed-loop drain-inclusive writes/s per database, shared/native =
  394k/432k = 0.91; the drive was 93% busy with the shared worker (76% native). Per the decision rule,
  the paper states that on a shared drive, sharing the GPU lowered throughput at N = 4.
- **Y-E10d: not supported.** Write amplification, trigger-16/shared = 3.68/4.05 = 0.91 (bar 0.9).
- Not hypothesized: closed-loop shared/native drain-inclusive throughput was 1.48x at N = 1 (811k vs
  548k) and 1.23x at N = 2 (640k vs 519k); with trigger 16, 1.57x, 1.32x and 0.99x at N = 1, 2, 4.
  Fixed-load worst p99 was 0.42x native at N = 1 and 0.55x at N = 2.

## The shared worker at a fixed load, E11 (registered 2026-12-08, before any E11 run)

The paper's fixed-load latency results (v3-openloop-fixed, N5) call the GPU inside one database
process. E11 measures write latency at a fixed offered load through the shared worker, which is
the paper's thesis.

- **Setup.** M5 exactly (pyke clients, malphite worker over RDMA, K = 4, fair; 4-core databases,
  50 M keys, LZ4, batches of 100, WAL off, `/dev/shm`), except that each database writes on a
  fixed schedule (`--rate`, latency counted from each write's scheduled time) and the window is
  60 s warm-up plus 180 s, then drain and full verification.
- **Load.** Per-database offered rates derived from M5's native N = 8 window rate (402k writes/s
  per database): 200k, 280k and 360k (50%, 70%, 90%) for both arms, and 560k for the shared
  worker only (above native's peak). N = 8.
- **Arms** (3 blocks, rate and arm shuffled within each block, seed 2300 + block): `native`,
  `service-gpu`.
- **Reported:** worst-database p99 and p99.9 write latency; schedule lag; achieved rate; client
  CPU per write; longest drain; CPU fallbacks; verification.

Hypotheses (medians over blocks):

- **Y-E11a:** at 360k writes/s per database, the shared worker's worst-database p99.9 write
  latency is at most 0.5× native's.
- **Y-E11b:** at 560k writes/s per database, the shared worker meets the offered rate (achieved
  within 2%) with worst-database p99.9 below 50 ms.

**Decision rule.** Reported whatever the outcome. If Y-E11a fails, the paper's latency claims stay
limited to direct offload (Table 6).

**Smoke test (2026-12-08, not reported).** `--rates 200000 --service-only-rates 560000` ran once
with 1 M keys and N = 2 on pyke and malphite (the E2-E5 builds): native and `service-fair` ran at
200k, `service-fair` alone at 560k; every database met its offered rate, verified every key, and
recorded its schedule lag; the shared worker had no CPU fallbacks.

**Outcome (written 2026-12-08, after the runs; data `data/multiplex/e11/e11.jsonl`, md5
7f9a7c650d82b55cc3f7a87724faccc1; analysis `multiplex/analyze_e11.py`).** All 21 trials (3 blocks)
completed; two block-3 trials were rerun after the interruption recorded below. Every database met
its offered rate (achieved 0.998-1.000), exited normally and verified every key; no CPU fallbacks.
Medians over blocks, slowest database:

| Rate/db | Native p99 / p99.9 (ms) | Shared p99 / p99.9 (ms) | CPU/write native / shared (us) |
|---|---|---|---|
| 200k | 4.5 / 7.3 | 2.8 / 11.5 | 11.32 / 6.26 |
| 280k | 121.6 / 302.0 | 4.7 / 28.3 | 10.75 / 5.76 |
| 360k | 1,073.7 / 1,342.2 | 11.5 / 48.2 | 10.04 / 5.32 |
| 560k | (not run) | 56.6 / 92.3 | - / 4.51 |

- **Y-E11a: supported.** At 360k, shared/native worst p99.9 = 48.2 / 1,342.2 = 0.04.
- **Y-E11b: not supported.** At 560k the shared worker met the rate (1.000) but its worst p99.9 was
  92.3 ms (blocks: 218.1, 92.3, 92.3), above 50 ms.
- Not hypothesized: at 200k native's worst p99.9 is lower (7.3 vs 11.5 ms), while shared p99 is
  lower (2.8 vs 4.5 ms). Native's worst schedule lag reached 536 ms at 360k; the shared worker's
  stayed at 0 ms up to 360k.

## Run plan for E10 and E11 (recorded 2026-12-08, before any E10 or E11 trial)

Launched after Saif announced the runs in the lab's long-experiments channel. Driver:
`results/rdma/rdma_campaign.py` at this commit, run on malphite from `/tmp/sa29ali/lsm-e`;
builds `build/e-rdma` (pyke) and `build/e-cuda` (malphite), the E2-E5 builds (CUDA 12.8), not
M5's. M5's environment is kept: server `LSM_RDMA_SERVER_BUDGET_MB=32768 LSM_RDMA_CACHE_MB=16384`,
databases `LSM_RDMA_CACHE_MB=4096`. One pyke login is held open for the whole chain. E11 runs
first, then E10; they never overlap.

- **E11:** `--experiment r9 --counts 8 --native-counts 8 --policies fair --engines 4 --rates
  200000,280000,360000 --service-only-rates 560000 --warmup-seconds 60 --duration-seconds 180
  --seed-base 2299 --gpu-telemetry --results-name e11.jsonl` (repetition r uses seed 2299 + r, so
  block 0 uses 2300).
- **E10, calibration (not reported):** native only, N in {1, 2, 4}, closed loop, one repetition,
  E10's settings (20 M keys, `--db-scratch /tmp/sa29ali/e10 --wal --min-free-gb 15`, 60 s
  warm-up plus 300 s). The offered rate for each N is 70% of that run's mean drain-inclusive
  writes/s per database, rounded down to 1,000, and is written to `e10-rates.json` before any
  reported E10 trial.
- **E10, closed loop:** `--counts 1,2,4 --native-counts 1,2,4 --policies fair --l0-triggers 16
  --seed-base 2099 --results-name e10-closed.jsonl` with E10's settings; arms and N shuffled
  within each of 3 blocks.
- **E10, fixed load:** the driver offers one rate list to every N, so each N runs as its own
  invocation (`--counts N --native-counts N --rates R_N --seed-base 2199`, results appended to
  `e10-fixed.jsonl`), N = 1, 2, 4 in that order; arms are shuffled within each block, but N is
  not shuffled across blocks. This deviates from the registration's "N shuffled within each block".
- **Recorded per database** (as in the smoke test): device write MiB/s, device busy fraction and
  queue depth for `nvme1n1`; IOPS are not recorded (the r9 driver has no `iostat`). The page cache
  is never dropped (no root).
- **Archive:** results are copied to `results/data/multiplex/e10` and `results/data/multiplex/e11`
  as soon as each campaign ends, with the run log.

## Run plan for E4 (recorded 2026-12-08, before any E4 trial)

E4 runs after E10 on the same hosts, from a separate tmux session that waits for the E10/E11
chain to finish. The command is the registered one, with an output directory on malphite:
`python3 rdma_campaign.py --hosts ~/rdma-private/rdma-hosts-e.json --experiment r10 --out
/tmp/sa29ali/runs/e4 --instances 4 --engines 4 --duration-seconds 240 --kill-at 60 --outage 60`
(30 s warm-up by default, 3 blocks, seed 1300 + block, 50 M keys per database on `/dev/shm`).
Like the registered command, it does not pass M5's RDMA buffer environment
(`LSM_RDMA_SERVER_BUDGET_MB`, `LSM_RDMA_CACHE_MB`); the r10 driver starts the server with the
defaults, as in the 2026-11-26 smoke test. Builds: `build/e-rdma` and `build/e-cuda`, as for E10
and E11. Results and the run log are archived to `results/data/rdma/e4`.

## Faster schedule for E4 and E10 (recorded 2026-12-08 13:59, before any E4 or E10 trial)

Saif asked for results the same day, so E4 and E10 are cut as follows. E11 is unchanged.
Every cut is decided before any E4 or E10 trial and is reported as a deviation.

- **Order:** E4 runs first, right after the last E11 trial, then E10. The separate E10
  calibration is dropped.
- **E4:** as in its run plan, but 2 blocks instead of 3 (`--repetitions 2`).
- **E10, closed loop:** N in {1, 4} (not 1, 2, 4); arms native and shared GPU with fair
  scheduling only (the level-0 trigger 16 arm is dropped); 2 blocks (`--repetitions 2`);
  M5's window, 30 s warm-up plus 120 s, instead of 60 s plus 300 s. Other E10 settings are
  unchanged (20 M keys, `--db-scratch /tmp/sa29ali/e10 --wal --min-free-gb 15`, seed base
  2099, M5's environment).
- **E10, fixed load:** N = 4 only, 2 blocks, the same window, seed base 2199. The offered rate
  is 70% of the closed-loop native N = 4 rate (median over blocks of the mean drain-inclusive
  writes/s per database), rounded down to 1,000, written to `e10-rates.json` before any
  fixed-load trial.
- **Consequences, stated in advance:** with 2 blocks, medians are means of two; with N = 2
  dropped the curve has two points; the level-0 trigger question stays open; the shorter
  window gives compaction less time to reach steady state on NVMe.

## Interruption and return to the full plan (recorded 2026-12-08 14:18, before resuming)

- **What happened.** At 13:57-13:59 a second working session on the same lab account stopped the
  E10/E11 chain and the queued E4 and started the faster schedule above. E11's twentieth trial
  (block 3) was killed mid-run and left no record; the 19 recorded E11 trials completed before
  the interruption and are unaffected, since every trial copies fresh databases and starts its own
  server. The faster schedule's first E4 trial started at 13:59:25 and its driver died before any
  result was recorded; no E4 or E10 data exist.
- **Decision (Saif, 2026-12-08, before 14:18).** The faster schedule is not used. The original plans apply unchanged:
  E11 resumes (the driver skips the 19 recorded trials and runs the two missing block-3 trials,
  `service-fair` at 200k and at 560k, in the registered order), then E10 as in "Run plan for E10
  and E11", then E4 as in "Run plan for E4" with 3 blocks. Only one session drives the lab hosts.

## Native RocksDB at 4 and 6 databases, completing M5 (registered 2026-12-08, before any run)

M5 measured native RocksDB at N = 1 and 8 only (`--native-counts 1,8`), so the paper's capacity
figure has no native points at N = 4 and 6, where the shared worker was measured. This fills them,
reproducing M5's native arm.

- **Run** after E4 ends (a waiting tmux session on malphite), on the same hosts: driver
  `results/rdma/rdma_campaign.py` at this commit (the M5 driver cannot run native-only arms);
  hosts file `rdma-hosts-m5.json` (M5's client build `~/lsm-tree/build/zyra-rdma` on pyke, the same
  12 four-core slots alternating NUMA nodes) with the scratch directory changed to
  `/dev/shm/sa29ali/m5n`, so the 50 M-key golden database is rebuilt by M5's build. M5's settings:
  `R9_FLAGS["native"]`, 50 M keys, LZ4, batches of 100, WAL off, 30 s warm-up plus 120 s, every key
  verified. Checked before registering: the current driver's native database configuration equals
  M5's except for the run-time parameters E11 changed on purpose.
- **Command:** `--experiment r9 --hosts rdma-hosts-m5n.json --out /tmp/sa29ali/runs/m5-native
  --counts 4,6 --native-counts 4,6 --policies "" --repetitions 3 --seed-base 3200
  --warmup-seconds 30 --duration-seconds 120 --results-name r9-native-4-6.jsonl` (native arms only;
  N shuffled within each of 3 blocks).
- **Reported** with `multiplex/analyze.py`'s M5 definitions: per-database writes/s in the window
  and drain-inclusive, longest drain, slowest database's p99.9, client CPU per write; and the
  shared/native drain-inclusive ratio at N = 4 and 6 against M5's shared arms (medians of three
  blocks each, different days, same hosts and builds).
- **No hypothesis**; descriptive. Whatever the result, Figure 1b and Table 6 show native at
  N = 1, 4, 6, 8. No smoke test is run, because pyke is measuring E10; if the first trial fails,
  the failure is recorded and the run is fixed before any reported trial.

**Outcome (written 2026-12-09; data `data/multiplex/m5-native/r9-native-4-6.jsonl`, md5
b7f5fdedb72f65462e5341a7acbc5326).** 6 trials, 2026-12-08 21:32-21:54, all verified. Medians over
blocks, per database: N = 4, 458k window and 451k drain-inclusive writes/s, longest drain 5.9 s,
slowest p99.9 11.0 ms; N = 6, 432k and 424k, 6.8 s, 11.0 ms. Against M5's shared arm (K = 4), the
drain-inclusive ratio is 1.92x at N = 4 and 1.93x at N = 6 (1.96x at N = 1, 1.99x at N = 8).

## Two databases, completing M5 (registered 2026-12-15, before any run)

M5 ran the shared worker at N = 1, 4, 6, 8 (the registered 10 and 12 did not fit pyke's memory, and
2 was never in the design), so the capacity figure has no point at N = 2. This adds N = 2 for both
designs on M5's hosts and builds.

- **Run** on malphite from `/tmp/sa29ali/lsm-e/results/rdma` (driver at this commit; its native and
  service arms are unchanged since M5), hosts file `rdma-hosts-m5n.json`: M5's client build
  `~/lsm-tree/build/zyra-rdma` (`lsm_system_bench` md5 2a95255a1978b132a295b47f7b493fbf on pyke)
  and worker build `~/lsm-tree/build/zyra-cuda` (`lsm_compaction_server` md5
  9543a78e067fd7bf93afd6ae2f7cbec5) on the Blackwell host, the slots used for N = 4 and 6, and the
  50 M-key golden database in `/dev/shm/sa29ali/m5n`. M5's settings: 50 M keys, LZ4, batches of
  100, WAL off, 30 s warm-up plus 120 s, every key verified; K = 4, fair; M5's server and client
  environment; GPU sampled once a second.
- **Command:** `--experiment r9 --hosts rdma-hosts-m5n.json --out /tmp/sa29ali/runs/m5-n2
  --counts 2 --native-counts 2 --policies fair --engines 4 --repetitions 3 --seed-base 3300
  --warmup-seconds 30 --duration-seconds 120 --gpu-telemetry --server-env
  "LSM_RDMA_SERVER_BUDGET_MB=32768 LSM_RDMA_CACHE_MB=16384" --client-env LSM_RDMA_CACHE_MB=4096
  --results-name r9-n2.jsonl` (the two arms shuffled within each of 3 blocks).
- **Check before reporting:** each new database's recorded configuration equals that of M5's
  databases of the same design, except its directory and the run's seed; otherwise the run is
  reported as not comparable and left out of the figure.
- **Reported** with M5's definitions (window and drain-inclusive writes/s per database, GPU busy,
  longest drain, slowest p99.9, cost per write) and the shared/native drain-inclusive ratio at
  N = 2; medians of three blocks, different days from M5, same hosts and builds.
- **No hypothesis**; descriptive. Whatever the result, Figure 1b-c and Table 6 add N = 2. No smoke
  test: the builds and driver arms have already run in M5 and its native follow-up.

**Outcome (written 2026-12-15, after the run; data `data/multiplex/m5-n2/r9-n2.jsonl`, md5
dd089916265c7fd5da2eb328de603be5, with the run log).** 6 trials, 2026-12-15 12:53-13:12, every
database exited normally and verified all 50 M keys, no CPU fallbacks. The check passed: every new
database's configuration equals M5's for its design except directory and seed. Medians over
blocks, per database: native 472k window and 470k drain-inclusive writes/s, longest drain 4.3 s,
slowest p99.9 11.0 ms, $0.211 per billion writes; shared worker 929k and 922k, GPU 37% busy,
1.2 s, 8.1 ms, $0.614. Shared/native drain-inclusive ratio 1.96x (blocks: 1.99, 1.95, 1.96 from
928/466, 920/471, 922/470). The capacity rule from N = 1 (19%) predicts 38% busy at N = 2;
compaction input per unit of GPU utilisation was 4.22 GiB/s, inside M5's 4.1-4.4.

## E4 after the fix (registered 2026-12-09, before any rerun trial)

- **Cause of the E4 failure (found 2026-12-09).** A compaction session (the CPU path's batched
  input decoding) keyed blocks by (footer `base_context_checksum`, offset). RocksDB draws that
  value from a thread-local generator seeded by the thread id, so SST files written by threads that
  reuse an id (for example short-lived subcompaction threads) can share it: in the 50 M-key golden
  database built by M5's client build, 5 of 86 SSTs share 2 values. When a CPU fallback compaction
  read two such files, their blocks at equal offsets got equal keys, and the duplicate check
  stopped the database with a Corruption status. The check prevented a worse outcome: without it,
  one file's decoded block could have been handed to the other. Only the fallback path uses these
  sessions, which is why no run without a worker failure hit it.
- **Fix** (commit b557101): sessions key blocks by RocksDB's block cache key
  (`BlockBasedTable::GetCacheKey`, unique per file and offset). Regression test
  `CompactionSessionTest.InputFilesSharingFooterContext` writes overlapping SSTs from short-lived
  threads (they share a footer context), ingests them and compacts them on the CPU path: it fails
  with `Corruption: duplicate block in compaction session` before the fix and passes after;
  `blocks.*`, `remote.compaction` and `remote.compaction.unix` pass.
- **Rerun.** On malphite, `include/lsm_lab/compaction_batch.hpp` in `/tmp/sa29ali/lsm-e` (identical
  to the pre-fix version, md5 c8ca2e578b99d8ee30634259c2f6c56f) is replaced by the fixed file and
  only `build/e-rdma` (the databases' build on pyke) is rebuilt; the worker build `build/e-cuda` is
  unchanged. The regression test is built and run in the same tree on Linux before any trial. Then
  E4 runs exactly as in "Run plan for E4" (`--instances 4 --engines 4 --duration-seconds 240
  --kill-at 60 --outage 60`, 3 blocks, seed 1300 + block) into a fresh output directory,
  `/tmp/sa29ali/runs/e4-fixed`, archived to `results/data/rdma/e4-fixed`.
- **Hypotheses and decision rule** unchanged (Y-E4a-c). The first E4 run stays reported as the
  failure that was found; the paper reports both.
- **Correction before any rerun trial (2026-12-09).** Run on Linux, the regression test still
  failed after b557101: the key was decoded from a `Slice` into a destroyed temporary `CacheKey`,
  which read as zeros under gcc -O3 (macOS happened to pass). Fixed in the next commit by keeping
  the `CacheKey` alive; a temporary trace showed four test files sharing one footer context
  (253d9f16) with four distinct session keys. With the corrected fix, `blocks.*`,
  `remote.compaction` and `remote.compaction.unix` pass on Linux (malphite, `build/e-rdma`) and
  macOS. The rerun uses this build (client `lsm_system_bench` md5 616bf2c7f2c12c46c2a9abdaec30444c).

**Outcome of the rerun (written 2026-12-09, after the runs; data `data/rdma/e4-fixed/r10-failure.jsonl`,
md5 364b08abddcc430fe7724ae1e8f10f06; analysis `rdma/analyze_e4.py`).** 9 trials, 2026-12-09
07:07-07:55, kill at database second 90 and restart 60 s later in every `service-kill` trial.
- **Y-E4a: supported (3 of 3 blocks).** Every database in every trial exited normally and verified
  all 50 M keys; in the `service-kill` trials each database fell back to the CPU 84-102 times
  (342, 367, 388 per trial).
- **Y-E4b: supported.** Summed writes/s during the outage / native in the same seconds: 1.05, 1.15,
  1.17 (median 1.15).
- **Y-E4c: supported.** Recovery 8, 14, 13 s (median 13).
- Per-database drain-inclusive writes/s, medians over blocks: `service` 896k, `service-kill` 799k,
  `native` 466k.

## Fixing E10's throughput loss: aligned file cuts and an adaptive level-0 trigger, E12 (registered 2026-12-09, before any E12 trial)

E10 found that at N = 4 on pyke's shared system NVMe, the shared worker wrote 0.91x native's
drain-inclusive writes/s per database (Y-E10c failed; the drive was 93% busy) and its client CPU
per write was 0.62x native's (Y-E10a failed against 0.6). E10's results stand as measured and are
reported. E12 tests two changes to the code aimed at the cause, extra bytes written per user byte:

- **Aligned file cuts.** RocksDB ends an output file when the next key enters a new file of the
  level below the output (a grandparent), so later compactions of that file overlap fewer files.
  With built output, the client applies that rule only at the first key of each GPU-built block, so
  a file can run up to one block past a boundary and overlap one more grandparent. The client now
  sends the grandparents' smallest and largest keys with each job, and the worker (CPU reference
  and CUDA) also starts a block wherever a boundary falls between two entries. `LSM_ALIGNED_CUTS=0`
  restores the earlier behaviour. Check (macOS, cpu_merge worker; not reported): in an L0-to-L1
  compaction of 200 k keys over 18 L2 files (`lsm_compaction_bench --grandparents`), native's 9
  output files overlap 18 L2 files in total; built output overlaps 26 without the change and 18
  with it, and every version matches native. That case is now part of `remote.compaction`.
- **Adaptive level-0 trigger** (`lsm_system_bench --adaptive-l0 true`;
  `include/lsm_lab/adaptive_l0.hpp`). Offloaded compaction keeps level 0 nearly empty, so each
  L0-to-L1 compaction carries little new data. Every second the benchmark feeds the database
  device's utilisation to a controller that raises every database's
  `level0_file_num_compaction_trigger` one step (4, 8, 16) when the mean over the last 5 s is at
  least 0.80, at most once per 5 s, and lowers it one step when the mean over the last 10 s is at
  most 0.50, at most once per 10 s. Stall limits are unchanged; without a device (tmpfs) the
  trigger never moves. Each change and the seconds spent at each trigger are recorded.
- **What is already known.** E10's static trigger 16 gave 0.99x native at N = 4. Under a busy drive
  the adaptive trigger is expected to reach 16 within about 10 s, so its closed-loop result should
  be close to static trigger 16's; its purpose is to keep the default trigger (and a small level 0
  for reads) when the drive is not busy, which this write-only experiment does not measure. The
  CPU per write left with the shared worker is mostly foreground writes, WAL and flush, which
  neither change targets; Y-E12c may fail.

- **Setup.** E10's N = 4 closed-loop and fixed-load settings exactly (M5 environment, 20 M keys per
  database, `--db-scratch /tmp/sa29ali/e10 --wal --min-free-gb 15`, 60 s warm-up plus 300 s window,
  then drain and full verification), with code and driver at the commit that adds this entry,
  built fresh for both hosts (`build/e-rdma` for pyke's databases, `build/e-cuda` for malphite's
  worker; the job format changed, so both are rebuilt). Fixed-load rate: E10's frozen N = 4 rate,
  305,000 writes/s per database (`data/multiplex/e10/e10-rates.json`).
- **Arms, closed loop** (3 blocks, arms shuffled within each block, seed 2400 + block): `native`;
  `service-fair-nocuts` (E10's `service-gpu` behaviour); `service-fair-cuts`;
  `service-fair-adaptive-nocuts`; `service-fair-adaptive-cuts`; `service-fair-l0-16` (static
  trigger 16, with cuts).
- **Arms, fixed load** (3 blocks, seed 2500 + block): `native`, `service-fair-nocuts`,
  `service-fair-adaptive-cuts`.
- **Reported** as in E10, plus each adaptive trial's trigger changes and seconds at each trigger.

Hypotheses (N = 4, medians over blocks):

- **Y-E12a (cuts):** closed-loop drain-inclusive write amplification of `service-fair-cuts` is at
  most 0.97x `service-fair-nocuts`'s.
- **Y-E12b (throughput):** closed-loop drain-inclusive writes/s per database of
  `service-fair-adaptive-cuts` is at least 0.95x native's (E10's bar).
- **Y-E12c (CPU):** closed-loop client CPU per write of `service-fair-adaptive-cuts` is at most
  0.6x native's (E10's bar).
- **Y-E12d (latency kept):** fixed-load worst-database p99 write latency of
  `service-fair-adaptive-cuts` is at most 0.5x native's (E10's bar).
- **Manipulation check (not a hypothesis):** in closed loop, the adaptive arms spend at least half
  of the window at trigger 16; if they do not, Y-E12b and Y-E12c are reported as not testing the
  controller.

**Decision rule.** Reported whatever the outcome, next to E10. If Y-E12b holds, the paper states
that with these two changes the shared worker matched native throughput at N = 4 on the shared
drive, and that E10 measured the earlier code. If it fails, the paper keeps E10's statement. The
comparison with `service-fair-l0-16` is reported either way: if static trigger 16 does as well as
the adaptive trigger, the paper says so.

**Run plan.** Main is merged and pushed with this entry before any trial. On malphite,
`/tmp/sa29ali/lsm-e` is updated to that commit (current binaries backed up), `~/rdma-private/e_build.sh`
rebuilds both builds, the client is copied to pyke, and the E10 driver invocation runs twice
from `/tmp/sa29ali/lsm-e/results/rdma` into `/tmp/sa29ali/runs/e12`:
closed loop `--experiment r9 --counts 4 --native-counts 4 --policies "" --arms
service-fair-nocuts,service-fair-cuts,service-fair-adaptive-nocuts,service-fair-adaptive-cuts
--l0-triggers 16 --seed-base 2399 --results-name e12-closed.jsonl`, then fixed load `--rates 305000
--arms service-fair-nocuts,service-fair-adaptive-cuts --seed-base 2499 --results-name
e12-fixed.jsonl`, both with E10's settings. Smoke test first with 1 M keys and N = 2 (not
reported). Archived to `results/data/multiplex/e12`.

**Builds and smoke tests (2026-12-09, before any E12 trial; not reported).** `/tmp/sa29ali/lsm-e`
holds `git archive 2082c1a`; `e_build.sh` rebuilt both builds (worker `build/e-cuda/lsm_compaction_server`
sha256 42b0e35f..., client `build/e-rdma/lsm_system_bench` md5 faabc7bb554a1815bd22ed1913fd844a, copied
to pyke; earlier binaries kept in `/tmp/sa29ali/bak-pre-e12` on malphite and
`/tmp/sa29ali/lsm_system_bench.pre-e12` on pyke). On malphite (Linux, CUDA), `blocks.*`,
`remote.compaction` and `remote.compaction.unix` pass, and `remote_compaction_test.sh` passes with
the `cuda_merge` backend (grandparent case: native 18 L2 overlaps; CUDA built output 25 without
aligned cuts, 17 with them). The smoke test used N = 4 rather than 2, with 1 M keys and a 10 s plus
40 s window: all six closed-loop arms and three fixed-load trials (200k writes/s) ran, every key
verified, no CPU fallbacks, each arm's environment and flags were recorded as intended. The drive
was at most 46% busy, so the adaptive trigger stayed at 4. A separate check on pyke (one database,
200 k keys, `--adaptive-l0 true`, a `dd` with direct I/O loading the drive for its first seconds)
moved the trigger 4 to 8 at second 5 and 8 to 16 at second 10, then back to 8 at second 26 and 4 at
second 36 once the drive was idle, with no `SetOptions` error. Analysis script:
`multiplex/analyze_e12.py`.

**Outcome (written 2026-12-15, after the runs; data `data/multiplex/e12/`: e12-closed.jsonl md5
528ab9ae4f2b05940fa71ef085fd4c13, e12-fixed.jsonl md5 4eda40511e6fe913d25cc70e1380672c, with the
chain log; analysis `multiplex/analyze_e12.py`).** 27 trials, 2026-12-09 18:52-21:51 (18 closed loop,
9 fixed load), every database exited normally and verified all 20 M keys, no CPU fallbacks, no guard
event. The worker build's md5 in the log (a3df8d37...) is that of `build/e-cuda/lsm_compaction_server`
at 2082c1a. Medians over blocks, N = 4:
- **Y-E12a: supported.** Closed-loop write amplification, cuts/no cuts = 3.86/4.01 = 0.963.
- **Y-E12b: supported.** Closed-loop drain-inclusive writes/s per database, adaptive with cuts/native
  = 450k/438k = 1.029 (blocks 452k, 450k, 450k; native 437k, 439k, 438k).
- **Y-E12c: supported.** Closed-loop client CPU per write, adaptive with cuts/native = 3.55/5.99 =
  0.594.
- **Y-E12d: supported.** Fixed-load worst p99, adaptive with cuts/native = 109.1/243.3 ms = 0.448.
- **Manipulation check:** every adaptive database spent the whole window at trigger 16 (closed loop
  and fixed load), so the adaptive trigger was tested only in its raised state.
- Per the decision rule, the comparison with static trigger 16 is reported: `service-fair-l0-16`
  (with cuts) reached 1.033x native, the same as the adaptive arm (both WA 3.42, CPU 3.55 us). The
  adaptive trigger gave no measured benefit over static trigger 16 here. Without either change,
  the shared worker reproduced E10 (0.901x native); cuts alone 0.938x, adaptive alone 0.967x.
- Not hypothesized: closed-loop worst p99 was 32.5 ms for the adaptive arm against 6.8 ms native
  (drive 90% against 77% busy). At fixed load the adaptive arm wrote less (WA 3.47 against 4.71
  without the changes, 4.01 native) and kept the drive 59% busy (84% without the changes, 69%
  native).

## Native RocksDB at equal cost, E13 (registered 2026-12-15, before any E13 run)

Every sharing comparison so far gives native RocksDB the same four cores as each shared
database. At Equation 1's prices, a shared database at N = 8 costs its 4 cores ($0.357/h) plus
an eighth of the GPU and the worker's 4 cores ($3.363/h / 8 = $0.420/h), $0.777/h in total, the
price of 8.7 cores. E13 gives native RocksDB 8 cores per database, close to that price, and asks
whether sharing still wins on throughput, cost per write and latency.

- **Native on 8 cores** (design `native-8core`): its tuned 8-core settings from the v3 search
  (`configs/system/v3-headline.json`: 16 threads, 8 subcompactions, 8 background jobs, batches of
  100, adaptive yield off, pipelined writes off), in 8-core slots on pyke alternating NUMA nodes
  (0-7, 24-31, 8-15, 32-39, 16-23, 40-47; physical cores only). pyke has 48 physical cores, so
  `native-8core` runs at N = 4 and 6, not 8. Driver option `--native8-counts` (this commit; off by
  default); hosts files `rdma-hosts-m5n8.json` and `rdma-hosts-e8.json` copy `rdma-hosts-m5n.json`
  and `rdma-hosts-e.json` and add the 8-core slot list.
- **E13a, in memory, closed loop** (M5's hosts, builds, environment and settings: 50 M keys, LZ4,
  WAL off, 30 s plus 120 s, drain, every key verified; `rdma-hosts-m5n8.json`): `native` (4
  cores), `native-8core` and `service-fair` (K = 4, 4 cores) at N = 4 and 6, all in the same
  blocks (3 blocks, arms and N shuffled, seed 2600 + block).
- **E13b, in memory, fixed load** (as E13a, 60 s plus 180 s, latency from each write's scheduled
  time, as E11): N = 6; `native`, `native-8core` and `service-fair` at 200k, 280k and 360k
  writes/s per database, and `native-8core` and `service-fair` at 560k (3 blocks, seed 2700 +
  block).
- **E13c, durable** (E12's setup exactly: pyke's system NVMe, WAL on, 20 M keys, 60 s plus 300 s,
  15 GB guard, builds at 2082c1a; `rdma-hosts-e8.json`): N = 4, closed loop; `native`,
  `native-8core` and `service-fair-adaptive-cuts` (3 blocks, seed 2800 + block).
- **Cost** by Equation 1: a native database is charged its cores (4 or 8); a shared database its
  4 cores plus 1/N of the GPU and the worker's 4 cores.
- **Reported** with E10's and M5's definitions (`multiplex/analyze_e13.py`): drain-inclusive and
  window writes/s per database, client CPU per write, cost per billion writes, slowest p99 and
  p99.9, longest drain, CPU fallbacks, verification; fixed load also schedule lag and achieved
  rate.

Hypotheses (medians over blocks):

- **Y-E13a (throughput):** in memory at N = 6, `service-fair`'s drain-inclusive writes/s per
  database is at least `native-8core`'s.
- **Y-E13b (cost):** in memory at N = 6, `service-fair`'s cost per billion writes is at most
  `native-8core`'s.
- **Y-E13c (latency):** in memory at N = 6 and 360k writes/s per database, `service-fair`'s
  slowest p99.9 is at most 0.5x `native-8core`'s.
- **Y-E13d (durable cost):** on the drive at N = 4, `service-fair-adaptive-cuts`' cost per billion
  writes is at most `native-8core`'s.
- **Prediction, not evidence:** at N = 6 a shared database costs $0.918/h against $0.714/h for 8
  native cores, so Y-E13b needs the shared worker to write at least 1.29x as fast; M5's 816k
  against tuned 8-core native's earlier single-database peak (837k on the A6000 host) suggests it
  will not. On the drive at N = 4 ($1.198/h against $0.714/h) the shared worker would need 1.68x,
  so Y-E13d is expected to fail.

**Decision rule.** Reported whatever the outcome. If Y-E13a or Y-E13b fails, the paper no longer
argues that sharing gives "close to the same cost per write"; it states the measured costs and
argues from client CPU and latency. If Y-E13c fails, the fixed-load latency claim is limited to
equal cores, not equal cost. If Y-E13d fails, the paper states that on a drive the shared worker
costs more per write than 8-core native RocksDB.

**Outcome (written 2026-12-16; data `data/multiplex/e13/`: e13a-closed.jsonl md5
ce69c04549d761b18cd6a7cc912aaa18, e13b-fixed.jsonl 1afe32eca95d84aa750e6eeb141ea47f,
e13c-durable.jsonl 42cc4ef3ff1ddbdc6abbd1bda5328c0d, with the chain log; `multiplex/analyze_e13.py`).**
60 trials, 2026-12-15 15:12-19:57, every database verified, no CPU fallbacks, no guard event.
Medians over blocks:
- **Y-E13a: not supported.** In memory at N = 6, shared 809k against 8-core native 810k
  drain-inclusive writes/s per database (0.999; blocks 812/812, 808/810, 809/804). At N = 4,
  854k against 935k.
- **Y-E13b: not supported.** Cost per billion writes at N = 6: shared $0.315 against $0.245
  (1.29x); at N = 4, $0.389 against $0.212.
- **Y-E13c: not supported.** At 360k writes/s per database, slowest p99.9: shared 58.7 ms against
  9.4 ms for 8-core native (6.2x); 4-core native 1,208 ms. At 560k: shared 88.1 ms against 142.6 ms
  for 8-core native, which fell up to 86 ms behind schedule (shared 15 ms).
- **Y-E13d: not supported.** On the drive at N = 4: shared (adaptive, cuts) 452k at $0.735 against
  8-core native 682k at $0.291 (2.53x the cost per write).
- Client CPU per write, shared against 8-core native: 3.99 against 8.75 us in memory at N = 6
  (2.2x less), 5.29 against 12.68 us at 360k, 3.59 against 5.40 us on the drive.
- Per the decision rule, the paper no longer argues cost parity: at equal cost, 8-core native
  RocksDB matched the shared worker's throughput in memory, cost less per write, and had lower
  tail latency at fixed loads up to 90% of 4-core native's rate; the shared worker kept the lower
  client CPU per write and the lower tail above that rate.


## Sharing on durable storage with the fixed code at 1 and 2 databases, E14 (registered 2026-12-15, before any E14 run)

E12 measured the fixed code (aligned file cuts and the adaptive trigger) only at N = 4. E14 adds
N = 1 and 2 so the paper can show a durable-storage curve on one code version, and rechecks the
in-memory headline on the current code.

- **E14a, durable:** E12's setup exactly (pyke's system NVMe, builds at 2082c1a, 20 M keys, WAL
  on, 60 s plus 300 s, 15 GB guard, `rdma-hosts-e.json`), N in {1, 2}. Closed loop: `native`,
  `service-fair-adaptive-cuts`, `service-fair-l0-16` (3 blocks, N and arms shuffled, seed 2900 +
  block). Fixed load at E10's frozen rates (382k at N = 1, 366k at N = 2, one invocation per N,
  seed 3000 + block): `native`, `service-fair-adaptive-cuts`.
- **E14b, in memory, current code:** M5's settings at N = 8, `service-fair` (K = 4) and `native`,
  3 blocks (seed 3100 + block), with the builds at 2082c1a (`rdma-hosts-e.json`, its existing
  50 M-key golden database in `/dev/shm/sa29ali`), against M5's N = 8 result on the November
  builds.
- **Reported** as E10/E12 (`multiplex/analyze_e14.py`).

Hypotheses (medians over blocks):

- **Y-E14a:** on the drive, closed-loop drain-inclusive writes/s per database of
  `service-fair-adaptive-cuts` is at least 1.2x native's at N = 1 and at least 1.0x at N = 2.
- **Y-E14b:** in memory at N = 8, the current code's drain-inclusive shared/native ratio is within
  5% of M5's 1.99x.

**Decision rule.** Reported whatever the outcome. The paper's durable-storage curve uses E14a and
E12. If Y-E14b fails, the in-memory headline is restated with the current code's numbers.

**Outcome (written 2026-12-16; data `data/multiplex/e14/`: e14a-closed.jsonl md5
26da9f341b83f4765816cf9c94f31062, e14a-fixed.jsonl f7894cc920bb4d113588ba496f1245e7,
e14b-memory.jsonl cf799dbc0a1f3c4c599a5a4fdf9cdb49; `multiplex/analyze_e14.py`).** 36 trials, every
database verified, no fallbacks, no guard event.
- **Y-E14a: supported.** On the drive, adaptive with cuts / native drain-inclusive writes/s per
  database: 1.53x at N = 1 (834k against 546k), 1.39x at N = 2 (717k against 517k); static trigger
  16 gave 1.61x and 1.40x. At fixed load, slowest p99: 65.0 against 159.4 ms (N = 1, 382k) and 100.7
  against 209.7 ms (N = 2, 366k).
- **Y-E14b: supported.** In memory at N = 8 on the current code: 807k against 400k (2.02x; M5
  1.99x), cost $0.267 against $0.248 per billion writes.


## Two database hosts and isolation over RDMA, E15 (registered 2026-12-15, before any E15 run)

The paper describes a rack pool, but every multi-database result runs all databases on one host,
and its isolation result (X4) ran the worker on the databases' own host, where light databases on
the worker's NUMA node reached 4.2-4.5x their solo p99.9. E15 runs databases on two hosts and
repeats the isolation test with the worker on its own host.

- **Hosts.** pyke as before; malphite as the second database host (Saif's choice, 2026-12-15:
  the only other host on the RoCE network that we can use). malphite also runs the worker (cores
  0-3); its database uses cores 4-7 (one NUMA node, 10 cores) and reaches the worker over RDMA
  through the NIC's loopback, like pyke's databases. The paper states that this database shares a
  host with the worker. Hosts file `rdma-hosts-e15.json`: `rdma-hosts-m5n.json` plus `client2`
  (malphite, slot 4-7, scratch `/dev/shm/sa29ali/e15`, its own 50 M-key golden database built by
  M5's client build).
- **Settings.** M5's builds, environment and database settings (50 M keys, LZ4, WAL off, 30 s plus
  120 s, drain, every key verified). Driver `rdma_campaign.py --experiment r12` (this commit).
- **E15a, sharing** (`--phase sharing`, 3 blocks, arms shuffled, seed 3200 + block): K = 4, fair.
  `service-1host`: 8 databases on pyke (M5's placement); `service-2host`: 7 on pyke and 1 on
  malphite; `native-1host`: 8 native databases on pyke.
- **E15b, isolation over RDMA** (`--phase isolation`, 3 blocks, seed 3300 + block): K = 1, as X4.
  One heavy database writes without a rate limit; three light databases are paced at 363k
  writes/s each, X4's light rate (latency from each write's scheduled time). `iso-solo`: one light database alone;
  `iso-fifo` and `iso-fair`: the heavy database on pyke slot 0 and the lights on slots 1-3, FIFO
  and fair; `iso-fair-heavy-remote`: the heavy database on malphite, the lights on pyke, fair.
- **Reported** (`multiplex/analyze_e15.py`): per-database drain-inclusive and window writes/s,
  slowest/fastest ratio, per-host means, slowest p99.9, CPU fallbacks, GPU busy; for E15b, each
  light database's p99 and p99.9, achieved rate and schedule lag, against `iso-solo`.

Hypotheses (medians over blocks):

- **Y-E15a (two hosts):** `service-2host`'s drain-inclusive writes/s per database is within 5% of
  `service-1host`'s, with no CPU fallbacks, and its slowest database is at least 0.9x its fastest.
- **Y-E15b (isolation):** under `iso-fair`, the light databases' worst p99.9 is at most 1.5x
  `iso-solo`'s (X4 registered the same bound and measured 4.46x with the worker on the
  databases' host).
- **Not a hypothesis:** `iso-fifo` and `iso-fair-heavy-remote` are reported against `iso-fair`.

**Decision rule.** Reported whatever the outcome. If Y-E15a fails, the paper does not claim that
databases on several hosts share the worker as well as on one. If Y-E15b fails, the paper states
that fair scheduling did not bound light databases' tail latency over RDMA either.

**Smoke test** before block 0 with 1 M keys (not reported): both phases, one block, every database
verified, malphite's database reaches the worker over RDMA.

**Outcome (written 2026-12-16; data `data/multiplex/e15/`: e15a-sharing.jsonl md5
2be40aca8350c4cc0b4b3e50aa6bf51f, e15b-isolation.jsonl 0a6f149c7ae2ec71ad3c3715b71273b1, with the
queue log; `multiplex/analyze_e15.py`).** 21 trials, every database verified, no fallbacks.
- **Y-E15a: not supported.** Two hosts against one: 768k against 778k drain-inclusive writes/s per
  database (0.986, within 5%), no fallbacks, but the slowest database wrote 0.84x the fastest
  (bar 0.9): malphite's database, which shares its 10-core host with the worker, averaged 647k
  against 785k for pyke's seven.
- **Y-E15b: supported.** With the worker on its own host and K = 1, the light databases' worst
  p99.9 was 28.3 ms under fair against 28.3 ms solo (1.00x; X4 measured 4.46x with the worker on
  the databases' host); FIFO 32.5 ms; heavy database on malphite 35.7 ms. Every light database met
  its rate with no schedule lag.


## Run queue for E13, E14, E9, E15 and E3 (recorded 2026-12-15, before any E14, E9, E15 or E3 trial)

On malphite, in this order, one at a time (scripts in `rdma/queue/`): E13 (`e13_chain.sh`,
started 15:12), E14 (`e14_chain.sh`), rebuild of `/tmp/sa29ali/lsm-e9` at 916b2a0 and the E9 gate
rerun on pyke (`after_e13.sh`, `e9_rebuild.sh`), then `overnight.sh`: E9 only if
`gates_ok.py` passes; E15; E3. Each smoke test (1 M keys, not reported) is checked by
`smoke_ok.py` (every database exited normally and verified all keys, no CPU fallback, no guard
event) before that experiment's reported runs start; if it fails, the experiment is not run.
Drivers: `rdma_campaign.py` at ef11cdb (E13, E14) and 91ee0de (E9, E15, E3), copied to
`/tmp/sa29ali/drivers/`. E2 runs after this queue.

## Equal cost with equal tuning at the GPU's capacity, E16 (registered 2026-12-17, before any E16 trial)

E13 compared a shared database with 8-core native RocksDB at N = 4 and 6, where a shared database
costs $1.198/h and $0.918/h against $0.714/h, so its "equal cost" comparison was at unequal cost.
The price parity point, $0.357/h + $3.363/h / N = $0.714/h, is N = 9.4, which 50 M-key databases
cannot reach on pyke (M5: at most 8 fit in `/dev/shm`). E13 also gave 8-core native its tuned
settings from the v3 search while the shared databases kept M5's untuned settings, and its worker
was built before the direct-upload change (f5e4af7). E16 removes these three differences. It does
not remove two others, which stay as stated limits: the GPU is an RTX PRO 6000 Max-Q Workstation
Edition in a PCIe Gen 3 slot (malphite's maximum), priced as the Server Edition in AWS g7e, and the
GPU's capacity on this testbed is set by Gen 3 copies (copy engines 84% active, kernels 31%, in the
exploratory Nsight profile). No lab host has a GPU, PCIe Gen 4 or 5, and RDMA together (checked
2026-12-17: nasus has Gen 4 and RDMA but no GPU; zyra has no RDMA).

- **Hosts and builds:** databases on pyke (4-core slots `db_slots`, 8-core slots `db_slots_8`, as
  E13), the worker on malphite (K = 4 engines; M5 found K = 8 gives 1.00x K = 4 at N = 8, so K is
  not tuned). Both from commit f5e4af7: the worker is `/tmp/sa29ali/lsm-cap/build/cuda-86`
  (sources checked identical to f5e4af7; sha256 162bcb09...ca13), the client a fresh build of
  f5e4af7 in `/tmp/sa29ali/lsm-e16/build/e-rdma` (E3's build options; `lsm_system_bench` sha256
  18d93fbb...ed13). Hosts file
  `rdma-hosts-e16.json` (E13's `rdma-hosts-e8.json` with repo `/tmp/sa29ali/lsm-e16` and scratch
  `/dev/shm/sa29ali/e16`). Driver: `rdma_campaign.py` at this commit, which adds `--design-flags`
  (flags for one design only) and `--native-counts none`.
- **Workload:** E13a's (in memory, LZ4, WAL off, batches of 100, 30 s plus 120 s, drain, every key
  verified, server `LSM_RDMA_SERVER_BUDGET_MB=32768 LSM_RDMA_CACHE_MB=16384`, client
  `LSM_RDMA_CACHE_MB=4096`, GPU telemetry) except 40 M keys per database, so that 10 databases
  fit in `/dev/shm` (the same total as M5's 8 x 50 M). Every arm uses 40 M keys. E10's free-space
  guard is on at 3 GB (a refused or stopped trial is recorded, not dropped). Scripts:
  `rdma/queue/e16_tune.sh` (smoke test and phase 1) and `rdma/queue/e16_main.sh` (phase 2).
- **Smoke test (1 M keys, not reported):** one driver run at T = 16 with `service-fair` at N = 2
  and both native designs at N = 2, checked by `smoke_ok.py`; if it fails, E16 does not run and
  the failure is recorded here.
- **Phase 1, tuning (1 block, exploratory, used only to choose settings):** level-0 trigger
  T in {4, 8, 16, 24}, with `max-bytes-for-level-base` = T x 64 MiB, `l0-slowdown` = max(20, 2T)
  and `l0-stop` = max(36, 3T) (T = 4 is RocksDB's default shape). Each T is one driver run with
  `--extra-flags`, covering `service-fair` at N = 8, `native` (4 cores) at N = 8 and
  `native-8core` at N = 6, in shuffled order (seed 3200 + T). The four runs go in the order
  T = 16, 4, 24, 8.
- **Selection rule (fixed here):** for each design, the T with the lowest cost per billion writes
  (drain-inclusive writes/s, Equation 1 prices). If another T is within 2% of the lowest, the
  smaller T is chosen. The chosen T are recorded here and pushed before phase 2.
- **Phase 2, main (3 blocks, seed 3300 + block, arms and N shuffled):** each design at its chosen
  T (`--design-flags`): `service-fair` at N in {6, 8, 10}, `native` at N in {8, 10},
  `native-8core` at N = 6 (pyke's limit).
- **Cost:** Equation 1 as in E13 (core $0.08925/h; GPU $3.0061/h; worker 4 cores; a shared
  database pays 4 cores plus 1/N of GPU and worker). At N = 10 a shared database costs $0.693/h,
  at most 8-core native's $0.714/h.
- **Reported:** drain-inclusive and window writes/s per database, cost per billion writes,
  client CPU per write, slowest p99.9, longest drain, GPU utilisation and worker input GiB/s,
  CPU fallbacks, verification, every cell; the GPU price at which each shared cell's cost per
  write equals the cheapest native cell's.

Hypotheses (medians over blocks, drain-inclusive):

- **Y-E16a (equal cost):** at N = 10, `service-fair`'s writes/s per database is at least
  `native-8core`'s.
- **Y-E16b (cost):** the lowest cost per billion writes of `service-fair` over N in {6, 8, 10} is
  at most the lowest of `native` (N in {8, 10}) and `native-8core`.
- **Prediction, not evidence:** M5 at N = 8 (50 M keys, untuned, before direct upload) gave
  $0.258 against 4-core native's $0.246 and a break-even GPU price of $2.73/h; from N = 6 to 8 the
  GPU was 96-98% busy and total writes/s still rose 28% (mostly deferred compaction). We expect
  both hypotheses to be decided within about 10%, and Y-E16b more likely to fail than hold.

**Decision rule.** Reported whatever the outcome. If Y-E16b holds, the paper may state that at the
GPU's capacity on this testbed, sharing costs no more per write than the cheapest native
configuration tested, with the Gen 3 and pricing limits above. If it fails, the paper states the
measured costs and the break-even GPU price, and argues from client CPU and latency (E13's decision
rule stands). Either way E13's results remain reported.

**Smoke test and phase 1 (2026-12-17 08:40-09:25; data `data/multiplex/e16/`, e16-tune-t4.jsonl md5
b3964badf8d95c87baf9898fd185d70a, -t8 b8a0ab8cd6763d0c307d708dbd7d2f71, -t16
62a41f9d8a65f2a41d7a6ff57173e26a, -t24 ebabd4d53304ef1e9f37f3439ca79d86;
`multiplex/analyze_e16.py`).** The smoke test passed `smoke_ok.py`. All 12 tuning trials exited
normally, verified every key and had no CPU fallback. Cost per billion writes (drain-inclusive, one
block) at T = 4 / 8 / 16 / 24: `service-fair` N = 8 $0.270 / 0.255 / 0.239 / 0.247; `native` N = 8
$0.243 / 0.201 / 0.174 / 0.166; `native-8core` N = 6 $0.231 / 0.192 / 0.214 / 0.194. **Chosen by the
rule: `service-fair` T = 16, `native` T = 24, `native-8core` T = 8.** Phase 2 runs
`e16_main.sh 16 24 8`. Tuning raised 4-core native's writes/s by 46% (409k to 596k) and the shared
worker's by 13% (798k to 903k), so this phase already points to Y-E16b failing.

**Outcome, phase 2 (written 2026-12-17, after the runs; data `data/multiplex/e16/e16-main.jsonl`
md5 8215014a088eecd18d2e684680482737, with `e16_main.log`; `multiplex/analyze_e16.py`).** 18 trials,
11:14-12:17, every database exited normally and verified every key, no CPU fallback, no guard event.
Medians over 3 blocks, drain-inclusive:
- `service-fair` (T = 16): 952k, 903k and 842k writes/s per database at N = 6, 8, 10, costing
  $0.268, $0.239 and $0.229 per billion writes; GPU 50%, 64% and 77% busy; client CPU 3.24-3.65 us
  per write; write amplification 2.90-2.96; slowest p99.9 7.1-7.6 ms.
- `native` (T = 24): 593k at N = 8 ($0.167) and 551k at N = 10 ($0.180); 5.70 and 6.09 us per
  write; write amplification 2.44-2.50.
- `native-8core` (T = 8): 1,033k at N = 6 ($0.192); 6.26 us per write; slowest p99.9 25.2 ms.
- **Y-E16a: not supported.** At N = 10 (equal cost per hour), shared 842k against 8-core native's
  1,033k writes/s per database (0.815).
- **Y-E16b: not supported.** Lowest shared cost $0.229 (N = 10) against 4-core native's $0.167
  (N = 8), 1.37x. Break-even GPU price $0.94/h (N = 6), $1.13/h (N = 8), $1.14/h (N = 10), against
  $3.01/h modelled.
- Per the decision rule, the paper states these costs and the break-even GPU price and argues from
  client CPU and latency. With both designs tuned, the shared worker still writes 1.52x as fast as
  4-core native per database at N = 8 (903k against 593k) with 1.66x less client CPU per write.

## Reads under a large level 0: YCSB A and B at three triggers, E17 (registered 2026-12-17, before any E17 trial)

E16's tuning was write-only, and 4-core native's best write shape (T = 24, a 1.5 GiB level 1) is
larger than any shape we found in shipped or published production settings: RocksDB, TiKV, MyRocks
and Kvrocks default to T = 4 with a 256-512 MB level 1, and Ceph's published write tuning uses
T = 8 with 1 GiB (sources: RocksDB tuning guide; TiKV `etc/config-template.toml`; Meta's MyRocks
my.cnf wiki; Kvrocks `kvrocks.conf`; Ceph blog, 2022). These systems keep level 0 small because
every point read checks every level-0 file. In E16's tuning block at equal T, the shared worker cost
1.11x (T = 4), 1.27x (8), 1.37x (16) and 1.49x (24) as much per write as 4-core native. E17
measures what a large level 0 costs native in reads, to decide which native shape is the fair
baseline for mixed workloads.

- **Hosts, builds, worker, keys, memory and timing:** E16's exactly (f5e4af7 builds,
  `rdma-hosts-e16.json`, K = 4, 40 M keys in `/dev/shm`, 30 s plus 120 s, drain, every key
  verified, GPU telemetry, free-space guard 3 GB). Driver at 5187bb3 (no change).
- **Workloads:** YCSB A (50% reads, 50% updates) and YCSB B (95% reads), uniform keys, with E3's
  YCSB settings for both designs (`--extra-flags`: 4 threads, one operation per write, 2
  background jobs, 4 subcompactions, adaptive yield on). Bloom filters are 10 bits per key, as in
  every earlier run.
- **Shapes:** T in {4, 8, 24}, each with E16's rule (`max-bytes-for-level-base` = T x 64 MiB,
  `l0-slowdown` = max(20, 2T), `l0-stop` = max(36, 3T)), the same T for both designs in a run.
- **Arms and blocks:** `service-fair` and `native` (4 cores), each at N = 8. One driver run per
  (workload, T, block), 6 per block; 3 blocks; within a block the 6 runs go in an order shuffled by
  seed 3500 + block; seed base 3500 + 10 x block + index in [A4, A8, A24, B4, B8, B24] (minus 1).
  Results `e17-{a,b}-t{T}-b{block}.jsonl`. Script `rdma/queue/e17_chain.sh`, which starts after
  E16's main phase ends, with a smoke test first (YCSB A, T = 4, 1 M keys, N = 2, `smoke_ok.py`;
  if it fails E17 does not run).
- **Reported:** per workload, T and design, medians over blocks: drain-inclusive operations/s per
  database, cost per billion operations (Equation 1, as E16), read p50 and p99 (mean over the 8
  databases), slowest write p99.9, client CPU per operation, write amplification, GPU busy.

Hypotheses (medians over blocks):

- **Y-E17a (reads, YCSB A):** native's read p99 at T = 24 is at least 1.2x its read p99 at T = 4.
- **Y-E17b (cost at the default shape, YCSB A):** at T = 4, `service-fair`'s cost per billion
  operations is at most 1.15x native's.
- **Y-E17c (reads, YCSB B):** as Y-E17a, for YCSB B.
- **Prediction, not evidence:** with data in memory and Bloom filters, an extra level-0 file
  costs a point read one filter probe when the key is absent, so Y-E17a and Y-E17c may fail.
  E1's YCSB A (uniform keys, default shape, a dedicated local GPU) gained 1.63x and 1.62x over
  native at 8 and 16 cores, so Y-E17b is more likely to hold than not.

**Decision rule.** Reported whatever the outcome. If Y-E17a or Y-E17c holds, the paper may treat
production-default shapes (T = 4 to 8) as the native baseline for mixed workloads, citing that
measured read cost, and must still report cost against native's write-only best (E16). If both
fail, native's write-tuned shape stays the baseline for cost in every workload. Y-E17b's result is
reported either way and is not by itself a cost-parity claim (E16's decision rule stands).

**Outcome (written 2026-12-17, after the runs; data `data/multiplex/e17/`, 18 files
`e17-{a,b}-t{4,8,24}-b{1,2,3}.jsonl` with `e17_chain.log`, md5s in the commit; `multiplex/analyze_e17.py`).**
Smoke test passed; 36 trials, 12:17-14:23, every database exited normally and verified every key, no
CPU fallback, no guard event. Medians over 3 blocks, N = 8:
- **Y-E17a: not supported.** YCSB A, native read p99 30.0 us at T = 4 and 34.6 us at T = 24
  (1.15x, below 1.2x); p50 13.1 against 15.9 us.
- **Y-E17c: not supported.** YCSB B, 27.5 against 28.5 us (1.04x).
- **Y-E17b: not supported.** YCSB A at T = 4: shared 407k against native 283k operations/s per
  database (1.44x) with 9.67 against 13.16 us of client CPU per operation, but $0.531 against $0.351
  per billion operations (1.51x).
- Not hypothesized: in YCSB A native was fastest at T = 24 (323k, $0.307); the shared worker's gain
  fell from 1.44x at T = 4 and 1.34x at T = 8 to 1.11x at T = 24. In YCSB B both designs ran at
  303-313k operations/s at every T (1.01x), so the GPU share is pure cost there ($0.69-0.70
  against $0.32-0.33). Slowest write p99.9 in YCSB A at T = 4 and 8: shared 0.3 and 0.1 ms against
  native 2.6 and 2.2 ms.
- Per the decision rule, native's write-tuned shape stays the cost baseline in every workload: in
  memory with Bloom filters, a large level 0 cost native's reads at most 15% at p99.

## Large databases sharing one GPU, E19 (registered 2026-12-17, before any E19 trial)

The cost advantage measured so far is for one 16-core database with its own GPU (the A6000 host,
priced as an L40S): 1.42x the writes of RocksDB's fastest configuration (32 cores) at 23% lower cost
per write. E19 asks whether that advantage holds when two or three such databases share one GPU over
RDMA, priced as the RTX PRO 6000 ($3.0061/h).

- **Hosts and builds:** E16's (f5e4af7; databases on pyke, worker on malphite, K = 4). Hosts file
  `rdma-hosts-e19.json`: `rdma-hosts-e16.json` with scratch `/dev/shm/sa29ali` (the existing 50 M-key
  golden) and two slot lists. `db_slots_16` is 0-15 (node 0), 24-39 (node 1), 16-23,40-47 (both
  nodes, memory interleaved); `db_slots_32` is 0-15,24-39 (both nodes, interleaved, as zyra's 32-core
  runs used `--membind=0,1`). The third 16-core database and the 32-core database span both NUMA
  nodes. Driver at this commit: native arms on C cores (`--wide-counts`, design `native-Ccore`),
  `--service-slots`, and memory interleaving for a slot that spans nodes.
- **Workload:** 50 M keys, in memory, LZ4, WAL off, batches of 100, 30 s plus 120 s, drain, every key
  verified, GPU telemetry, free-space guard 3 GB; server `LSM_RDMA_SERVER_BUDGET_MB=32768
  LSM_RDMA_CACHE_MB=16384`.
- **Shape:** RocksDB's default level-0 shape (no trigger flags) for every arm, as in the
  large-database result. Known from earlier runs: at 32 cores trigger 8 lowered native to 1.41M
  writes/s; at 4 cores a trigger of 24 raised native 45% (E16). Triggers 16 and 24 are not tested at
  16 or 32 cores.
- **Arms:**
  - `service-fair` on 16 cores per database (`--service-slots db_slots_16`), at N in {1, 2, 3}, with
    the tuned 16-core settings of our design (`configs/system/v3-headline.json`: 32 threads,
    4 subcompactions, pipelined writes, 16 background jobs; `--design-flags`). Each database gets
    `LSM_REMOTE_CONNECTIONS=16 LSM_RDMA_CACHE_MB=16384` (4 connections and 4 GiB per 4 cores, as in
    every earlier run).
  - `native-16core` at N in {2, 3} (tuned 16-core settings, v3-headline) and `native-32core` at
    N = 1 (tuned 32-core settings, `shared-mps/native32`: 64 threads, 32 subcompactions, 32
    background jobs).
- **Blocks:** 3, arms and N shuffled (seed 3600 + block). Smoke test first (1 M keys, every arm at
  its smallest N, `smoke_ok.py`); if it fails, E19 does not run. Script `rdma/queue/e19_chain.sh`.
- **Cost:** Equation 1: a native database pays its cores; a shared database its 16 cores plus 1/N of
  the GPU and the worker's 4 cores ($1.428/h plus $3.363/h / N).
- **Reported:** as E16 (drain-inclusive and window writes/s per database, cost per billion writes,
  client CPU per write, slowest p99.9, longest drain, write amplification, GPU busy, worker input
  GiB/s, fallbacks, verification), and the break-even GPU price against each native arm.

Hypotheses (medians over blocks, drain-inclusive):

- **Y-E19a (cost against RocksDB's fastest configuration):** the lower of `service-fair`'s costs per
  billion writes at N = 2 and 3 is at most `native-32core`'s.
- **Y-E19b (cost against equal cores):** the lower of `service-fair`'s costs at N = 2 and 3 is at most
  the lower of `native-16core`'s at N = 2 and 3.
- **Y-E19c (throughput):** at N = 2, `service-fair`'s writes/s per database is at least
  `native-32core`'s.
- **Prediction, not evidence:** from E16's tuning block at the default shape, the GPU handles about
  6.4M writes/s in total, so at N = 3 three 16-core databases near 2M writes/s each would saturate
  it. At about 2M writes/s per database the shared cost is about $0.33-0.35 per billion writes
  against roughly $0.50 for 32-core and $0.31 for 16-core RocksDB (earlier zyra numbers), so we
  expect Y-E19a and Y-E19c to hold and Y-E19b to be decided within about 10%.

**Decision rule.** Reported whatever the outcome. If Y-E19a and Y-E19c hold, the paper may state that
databases needing more write throughput than RocksDB reaches on 32 cores can share one GPU over RDMA,
each writing faster than 32-core RocksDB at lower cost per write, at RocksDB's default shape. If
Y-E19b fails, the paper must also state that 16-core RocksDB costs less per write for databases
whose rate it reaches. If Y-E19a fails, the paper makes no cost claim for sharing.

**Outcome (written 2026-12-17, after the runs; data `data/multiplex/e19/e19-main.jsonl` md5
988eb32e75cda6b87a10c529e50b1cb9, with the smoke file and `e19_chain.log`; `multiplex/analyze_e19.py`).**
Smoke test passed; 18 trials, 21:52-22:52, every database exited normally and verified every key, no
CPU fallback, no guard event. Medians over 3 blocks, drain-inclusive, per database:
- `service-fair` on 16 cores: 2,655k (N = 1), 2,666k (N = 2) and 2,282k (N = 3) writes/s, at $0.501,
  $0.324 and $0.310 per billion writes; GPU 48%, 82% and 89% busy; client CPU 3.84-4.36 us per write;
  slowest p99.9 29.4-33.6 ms; write amplification 4.35-5.58.
- `native-16core`: 1,690k (N = 2, $0.235) and 1,483k (N = 3, $0.267); 6.49 and 7.38 us per write;
  slowest p99.9 134.2 and 159.4 ms; write amplification 3.10-3.11.
- `native-32core`: 2,038k (N = 1, $0.389); 7.95 us per write; p99.9 285.2 ms; write amplification 3.24.
- In both designs the third database at N = 3, on the slot spanning both NUMA nodes, was the slowest
  (shared about 1,970-1,990k against 2,410-2,460k; native about 1,330-1,340k against 1,530-1,590k).
- **Y-E19a: supported.** Lowest shared cost $0.310 (N = 3) against 32-core native's $0.389 (0.80x);
  at N = 2, $0.324 (0.83x). Break-even GPU price against 32-core native: $4.26/h (N = 2), $4.95/h
  (N = 3), against $3.01/h modelled.
- **Y-E19b: not supported.** $0.310 against 16-core native's $0.235 (N = 2), 1.32x. Break-even GPU
  price against 16-core native: $1.29/h (N = 2), $1.14/h (N = 3).
- **Y-E19c: supported.** At N = 2, 2,666k against 32-core native's 2,038k writes/s per database (1.31x).
- Per the decision rule, the paper may state that 16-core databases sharing one GPU over RDMA each
  wrote faster than 32-core RocksDB, its fastest configuration here, at 17-20% lower cost per write,
  at RocksDB's default level-0 shape. It must also state that 16-core RocksDB cost less per write
  ($0.235) for databases whose rate it reaches (up to 1.69M writes/s per database at N = 2 on pyke).

## Changes after data collection

- **Cost analysis repriced (2026-11-14; analysis change only, no new runs).** Every cost
  figure had priced the GPU as an NVIDIA L4 ($0.6263/h), the cheapest AWS GPU, while the
  measured cards were an RTX A6000 (48 GiB) and an RTX PRO 6000 Blackwell (96 GiB). The L4
  has 24 GiB, less than the service's 4 engines need (30.7 GiB in M0), and its performance
  was not measured. The cost analysis now prices each measured GPU as the cheapest AWS GPU
  with at least its memory and bandwidth: the A6000 as an L40S ($1.6825/h, g6e.xlarge) and
  the RTX PRO 6000 as the same card ($3.0061/h, g7e.2xlarge) (`prices.json`,
  `gpu_pricing_rule`). Outcomes recorded above under the L4 price are left as recorded.
  Under the new prices: the tuned top-rate comparison (ours on 16 cores against RocksDB on
  32) still favours ours (23% lower cost per write); the same-rate comparison reverses (ours
  68% more); H30's cost ratio (12 cores, runs not yet final) rises from 0.59× to 0.96× of
  RocksDB's cost per hour, above its 0.7× threshold; X5's cost part and the M2 cost
  comparison reverse (service 24% and 4% more per write than RocksDB). Every comparison's
  break-even GPU price is reported so other prices can be applied. X5 was not supported on
  throughput either way.

- **GPU multiplexing, exploratory runs added after M1 and M3 (2026-11-12; not hypothesis
  tests; `data/multiplex/e1`, `e2`; seeds 113 and 114, 3 blocks):**
  - E1: in M1 the service's jobs waited 550–750 ms for one of its 4 engines while the GPU
    was 64–69% busy, so the service with 4, 6 and 8 engines and MPS were run again at
    4 × 8 and 6 × 4. Per database: 4 engines 1,210k and 578k, 6 engines 1,204k and 514k,
    8 engines 1,080k and 473k (10–14 out-of-memory re-queues per run), MPS 1,156k and 560k
    (17 and 124 CPU fallbacks). The service with 4 engines was 3–5% above MPS here, where
    M1 had it 2–17% below, so the two are not distinguished by these runs.
  - E2: in M3 the light tenant on another NUMA node was barely affected, so the M3 tenants
    were run with the same placement and rates as separate processes (no service) and
    through the service with 4 engines (fair). Light p99.9 on node 0: 23.1 ms (1.7× solo)
    without the service, 79.7 ms (5.85×) with 4 engines, although light jobs waited only
    51 ms. The slowdown comes from the service's work on node 0, not from its queue.

- **Shared GPU, first attempt (discarded, kept as `shared-gpu-attempt1`):** all
  4- and 8-instance trials failed. Native instances were killed by the kernel
  because every instance's memory was bound to NUMA node 0 (about 48 GB). GPU
  instances failed because a failed GPU allocation left a buffer reporting its
  old size, which led to an illegal memory access, and because the output path
  failed the compaction on GPU out-of-memory instead of falling back to the
  CPU. Fixes: multi-instance trials use `numactl --preferred` (prefer the
  GPU's node, allow spilling); allocation failures reset the buffer; GPU
  out-of-memory falls back to CPU compression and is counted. The fixes touch
  only failure paths. A full re-run is pending; single-instance results were
  unaffected.
- **Earlier-design campaigns, first attempt (stopped, kept as
  `prior-isolated-attempt1` and `prior-lz4-attempt1`):**
  - What happened: in the LZ4 campaign, the sort/merge and pipeline rebuilds
    were killed for lack of memory with batched writes and 4 background jobs.
    Trials are bound to NUMA node 0 (about 47 GB).
  - Cause 1: the CPU-decompress path decoded a whole job's input into one
    extra pinned buffer. It now decodes and uploads in 256 MiB chunks.
  - Cause 2: the pipeline rebuild still needs about 30 GB more pinned host
    memory than full offload, because the GPU returns its blocks uncompressed
    before RocksDB compresses them.
  - Change: every trial of the earlier-design campaigns, native and full
    offload included, now prefers node 0 but may spill to other nodes
    (`"memory": "preferred"`).
  - Both campaigns were restarted from scratch with the fixed build. The
    isolated sweep was re-run as well, so all designs use the same binary.
- **Earlier-design campaigns, second attempt (stopped, kept as
  `prior-isolated-attempt2` and `prior-lz4-attempt2`):**
  - What happened: all 115 completed trials exited cleanly. However, two
    pipeline-rebuild trials (batched writes, 4 background jobs) fell back to
    the CPU for 2–3% of jobs because the GPU ran out of memory.
  - Cause: the CPU-decompressed input was held on the GPU twice (as uploaded
    and as copied into place), which handicapped the rebuilds.
  - Change: the CPU-decoded blocks are now uploaded straight into place. Peak
    GPU memory of the pipeline rebuild fell to 24 GB (full offload: 13 GB),
    with no fallbacks.
  - Both campaigns were restarted from scratch with this build.
- **RDMA experiments with the hardware available (R1, R2, R6):**
  - **Topology:** the database node (Nasus) is connected over 100 Gb/s RoCE to one
    other machine (Jax), which runs the compaction server and both backups on
    separate cores. A third RDMA host on the same network was not available.
  - **CPU only:** no host has both a usable GPU and an RDMA card, so the server
    compacts on the CPU (`cpu_merge`) and every result is labelled "CPU". `cpu_merge`
    is our reference merge and takes about twice as long as RocksDB's own compaction
    for the same job (19.8 s against 10.0 s for 32-byte values). So "remote CPU" here
    understates a CaaS-LSM-style remote RocksDB compaction, and H17 cannot be tested
    until GPU-over-RDMA hardware is available.
  - **Interrupted R2 runs:** the first attempts were interrupted twice when the
    controlling laptop lost its connection. Unfinished runs were discarded and
    re-run, and the experiment driver now runs on the database node itself.
