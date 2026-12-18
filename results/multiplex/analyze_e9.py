"""E9: equal-cost RocksDB CPU pool over RDMA against the shared GPU worker (PREREGISTRATION.md, E9,
amendment of 2026-12-18: registered fallback, N = 4 databases on pyke's node 0, pools of 8, 16 and 24
cores on node 1, GPU worker on malphite).

Reads results/data/rdma/e9/r11-cpu-pool.jsonl and prints, per arm, medians over blocks of per-database
drain-inclusive and window writes/s (mean over databases), client CPU per write, slowest p99.9, longest
drain, worker cores busy and worker input GiB/s, fallbacks and verification, and cost per billion writes
by Equation 1 (a database pays its 4 cores plus 1/N of the GPU and its 4 worker cores, or 1/N of the
pool's P cores). Then Y-E9a and Y-E9b as registered.
Run: python3 results/multiplex/analyze_e9.py [directory]
"""
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze import CORE_HOUR, GPU_HOUR_REMOTE, SERVER_CORES  # noqa: E402

DATA = Path(__file__).resolve().parents[1] / "data" / "rdma" / "e9"
DB_CORES = 4
EQUAL_COST_POOL = 36


def pool_cores(design: str) -> int | None:
    return int(design.rsplit("-", 1)[1]) if design.startswith("service-cpu-") else None


def hourly(design: str, n: int) -> float:
    cost = DB_CORES * CORE_HOUR
    if design == "service-gpu":
        cost += (GPU_HOUR_REMOTE + SERVER_CORES * CORE_HOUR) / n
    elif pool_cores(design):
        cost += pool_cores(design) * CORE_HOUR / n
    return cost


def trial(record: dict) -> dict:
    results = list(record["results"].values())
    span = max(r["ingest_and_compact"]["seconds"] for r in results)
    server = record.get("server_statistics") or {}
    return {
        "drain": statistics.mean(r["ingest_and_compact"]["ops_per_second"] for r in results),
        "window": statistics.mean(r["throughput"]["ops_per_second"] for r in results),
        "cpu_us": statistics.mean(r["ingest_and_compact"]["cpu_microseconds_per_op"] for r in results),
        "p999_ms": max(r["write_latency"]["p999_ns"] for r in results) / 1e6,
        "drain_s": max(r["ingest_and_compact"]["drain_seconds"] for r in results),
        "server_cores": record["server_cpu_seconds"] / span if record.get("server_cpu_seconds") else None,
        "input_gib_s": server["merge_input_bytes"] / 2**30 / span if server.get("merge_input_bytes") else None,
        "fallbacks": sum((r.get("transform") or {}).get("merge_fallbacks") or 0 for r in results),
        "verified": len(results) == record["instances"]
                    and all(r["verification"]["keys"] == r["config"]["records"] for r in results)
                    and all(code == 0 for code in record["exit_codes"].values()),
    }


def main() -> int:
    directory = Path(sys.argv[1]) if len(sys.argv) > 1 else DATA
    cells = defaultdict(list)
    n = None
    for line in (directory / "r11-cpu-pool.jsonl").read_text().splitlines():
        record = json.loads(line)
        n = record["instances"]
        cells[record["design"]].append(trial(record))
    rows = {}
    f = lambda v, spec: format(v, spec) if v is not None else "-"
    print(f"N = {n} databases, medians over blocks\n")
    print("| Arm | Blocks | Drain/db (k/s) | Window/db (k/s) | $/B writes | CPU/write (us) | Slowest p99.9 (ms) | "
          "Longest drain (s) | Worker cores busy | Worker input (GiB/s) | Fallbacks | Verified |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    order = sorted(cells, key=lambda d: (d != "native", d != "service-gpu", pool_cores(d) or 0))
    for design in order:
        trials = cells[design]
        row = {k: statistics.median([t[k] for t in trials if t[k] is not None])
               if any(t[k] is not None for t in trials) else None
               for k in ("drain", "window", "cpu_us", "p999_ms", "drain_s", "server_cores", "input_gib_s")}
        row["cost"] = hourly(design, n) / (row["drain"] * 3600) * 1e9
        row["fallbacks"] = sum(t["fallbacks"] for t in trials)
        row["verified"] = all(t["verified"] for t in trials)
        rows[design] = row
        print(f"| {design} | {len(trials)} | {row['drain'] / 1e3:.0f} | {row['window'] / 1e3:.0f} | {row['cost']:.3f} | "
              f"{row['cpu_us']:.2f} | {row['p999_ms']:.1f} | {row['drain_s']:.1f} | {f(row['server_cores'], '.2f')} | "
              f"{f(row['input_gib_s'], '.2f')} | {row['fallbacks']} | {row['verified']} |")
    verdict = lambda ok: "supported" if ok else "not supported"
    gpu = rows.get("service-gpu")
    pools = {pool_cores(d): r for d, r in rows.items() if pool_cores(d)}
    if not gpu or not pools:
        return 0
    largest = max(pools)
    print()
    extrapolated = pools[largest]["drain"] * EQUAL_COST_POOL / largest
    ratio = gpu["drain"] / extrapolated
    print(f"Y-E9a: GPU drain/db {gpu['drain'] / 1e3:.0f}k / ({largest}-core pool {pools[largest]['drain'] / 1e3:.0f}k "
          f"x {EQUAL_COST_POOL}/{largest} = {extrapolated / 1e3:.0f}k, extrapolation) = {ratio:.3f} (>= 1.15): "
          f"{verdict(ratio >= 1.15)}")
    matching = [p for p in sorted(pools) if pools[p]["drain"] >= gpu["drain"]]
    if matching:
        cores, basis = matching[0], "measured"
    else:
        per_core = pools[largest]["input_gib_s"] / largest if pools[largest]["input_gib_s"] else None
        cores = gpu["input_gib_s"] / per_core if per_core and gpu["input_gib_s"] else None
        basis = f"extrapolated from the {largest}-core pool's input GiB/s per core"
    if cores:
        pool_cost = (DB_CORES * CORE_HOUR + cores * CORE_HOUR / n) / (gpu["drain"] * 3600) * 1e9
        print(f"Y-E9b: matching pool {cores:.1f} cores ({basis}) ${pool_cost:.3f}/B at the GPU arm's rate against "
              f"GPU ${gpu['cost']:.3f}/B: pool costs more = {pool_cost > gpu['cost']}: {verdict(pool_cost > gpu['cost'])}")
    for p, r in sorted(pools.items()):
        print(f"pool {p} cores: drain/db {r['drain'] / gpu['drain']:.3f}x GPU arm, cost {r['cost'] / gpu['cost']:.3f}x GPU arm")
    return 0


if __name__ == "__main__":
    sys.exit(main())
