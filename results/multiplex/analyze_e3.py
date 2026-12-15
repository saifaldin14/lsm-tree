"""E3: a dataset much larger than the block cache on pyke's system NVMe, through the shared worker
over RDMA (PREREGISTRATION.md, E3 and its 2026-12-15 deviation).

Reads results/data/rdma/e3/{e3-write,e3-ycsb}.jsonl (rdma_campaign.py r9, N = 1) and prints, per
workload and design, medians over blocks of drain-inclusive and window operations/s, CPU per
operation, p99 read latency, device busy fraction and read MiB/s, and stall fraction, then
Y-E3a,b.
Run: python3 results/multiplex/analyze_e3.py [directory]
"""
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data" / "rdma" / "e3"


def device(result: dict, key: str):
    return (((result.get("accounting") or {}).get("window") or {}).get("device") or {}).get(key)


def load(path: Path) -> dict:
    cells = defaultdict(list)
    if not path.exists():
        return cells
    for line in path.read_text().splitlines():
        record = json.loads(line)
        if record.get("guard"):
            print(f"guard event: {path.name} {record['design']} {record['guard']}")
            continue
        (result,) = record["results"].values()
        if record["exit_codes"] != {"db0": 0} or result["verification"]["keys"] != result["config"]["records"]:
            raise SystemExit(f"{path.name} {record['design']} block {record['repetition']} failed")
        read = result.get("read_latency") or {}
        cells[record["design"]].append({
            "drain": result["ingest_and_compact"]["ops_per_second"],
            "window": result["throughput"]["ops_per_second"],
            "cpu_us": result["ingest_and_compact"]["cpu_microseconds_per_op"],
            "read_p99_ms": read["p99_ns"] / 1e6 if read.get("p99_ns") else None,
            "busy": device(result, "utilisation"), "read_mib_s": device(result, "read_mib_s"),
            "stall": result.get("stall_fraction") or 0.0,
            "fallbacks": (result.get("transform") or {}).get("merge_fallbacks") or 0})
    return cells


def table(title: str, cells: dict) -> dict:
    out = {}
    if not cells:
        return out
    print(f"\n## {title}\n")
    print("| Design | Blocks | Drain ops/s (k) | Window ops/s (k) | CPU/op (us) | Read p99 (ms) | Device busy | "
          "Device read (MiB/s) | Stall | Fallbacks |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for design, trials in sorted(cells.items()):
        row = {}
        for key in ("drain", "window", "cpu_us", "read_p99_ms", "busy", "read_mib_s", "stall"):
            values = [t[key] for t in trials if t[key] is not None]
            row[key] = statistics.median(values) if values else None
        row["fallbacks"] = sum(t["fallbacks"] for t in trials)
        out[design] = row
        f = lambda v, spec: format(v, spec) if v is not None else "-"
        print(f"| {design} | {len(trials)} | {row['drain'] / 1e3:.0f} | {row['window'] / 1e3:.0f} | {row['cpu_us']:.2f} | "
              f"{f(row['read_p99_ms'], '.2f')} | {f(row['busy'], '.2f')} | {f(row['read_mib_s'], '.0f')} | "
              f"{row['stall']:.3f} | {row['fallbacks']} |")
    return out


def main() -> int:
    directory = Path(sys.argv[1]) if len(sys.argv) > 1 else DATA
    write = table("Write-only", load(directory / "e3-write.jsonl"))
    ycsb = table("YCSB A", load(directory / "e3-ycsb.jsonl"))
    verdict = lambda ok: "supported" if ok else "not supported"
    print()
    if {"native", "service-fair"} <= set(write):
        n, s = write["native"], write["service-fair"]
        throughput, cpu = s["drain"] / n["drain"], n["cpu_us"] / s["cpu_us"]
        print(f"Y-E3a: writes/s shared/native {throughput:.3f} (>= 0.95), CPU/write native/shared {cpu:.2f} (>= 1.3): "
              f"{verdict(throughput >= 0.95 and cpu >= 1.3)}")
    if {"native", "service-fair"} <= set(ycsb):
        n, s = ycsb["native"], ycsb["service-fair"]
        throughput, read = s["drain"] / n["drain"], s["read_p99_ms"] / n["read_p99_ms"]
        print(f"Y-E3b: ops/s shared/native {throughput:.3f} (>= 0.95), read p99 shared/native {read:.3f} (<= 1.10): "
              f"{verdict(throughput >= 0.95 and read <= 1.10)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
