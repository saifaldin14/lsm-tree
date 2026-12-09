"""E10: sharing one GPU across databases on durable storage (PREREGISTRATION.md, E10, with the
recorded deviation: pyke's system NVMe, 20 M keys, N in {1, 2, 4}).

Reads results/data/multiplex/e10/e10-closed.jsonl and e10-fixed.jsonl and prints, per load mode, arm
and N, medians over blocks of: per-database drain-inclusive and window writes/s, client CPU per
write, worst-database p99 and p99.9 write latency, longest drain, drain-inclusive write
amplification (mean over databases), device write MiB/s and busy fraction, stall fraction, CPU
fallbacks, verification and guard events; then Y-E10a-d at N = 4.
Run: python3 results/multiplex/analyze_e10.py [directory]
"""
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data" / "multiplex" / "e10"
ARM = {"native": "native", "service-fair": "service-gpu", "service-fair-l0-16": "service-gpu-l0"}


def device(result: dict, key: str):
    window = ((result.get("accounting") or {}).get("window") or {}).get("device") or {}
    return window.get(key)


def trial(record: dict) -> dict:
    results = list(record["results"].values())
    mean = statistics.mean
    write_mib = [device(r, "write_mib_s") for r in results]
    busy = [device(r, "utilisation") for r in results]
    return {
        "drain": mean(r["ingest_and_compact"]["ops_per_second"] for r in results),
        "window": mean(r["throughput"]["ops_per_second"] for r in results),
        "cpu_us": mean(r["ingest_and_compact"]["cpu_microseconds_per_op"] for r in results),
        "p99_ms": max(r["write_latency"]["p99_ns"] for r in results) / 1e6,
        "p999_ms": max(r["write_latency"]["p999_ns"] for r in results) / 1e6,
        "drain_s": max(r["ingest_and_compact"]["drain_seconds"] for r in results),
        "wa": mean(r["ingest_and_compact"]["write_amplification"] for r in results),
        "dev_mib_s": mean(w for w in write_mib if w is not None) if any(w is not None for w in write_mib) else None,
        "dev_busy": max(b for b in busy if b is not None) if any(b is not None for b in busy) else None,
        "stall": mean((r.get("stall_fraction") or 0.0) for r in results),
        "achieved": (mean(r["throughput"]["ops_per_second"] for r in results) / record["rate"]) if record.get("rate") else None,
        "fallbacks": sum((r.get("transform") or {}).get("merge_fallbacks") or 0 for r in results),
        "verified": len(results) == record["instances"]
                    and all(r["verification"]["keys"] == r["config"]["records"] for r in results)
                    and all(code == 0 for code in record["exit_codes"].values()),
    }


def load(path: Path) -> dict:
    cells = defaultdict(list)
    for line in path.read_text().splitlines():
        record = json.loads(line)
        if record.get("guard"):
            print(f"guard event: {path.name} {record['design']} N={record['instances']} {record['guard']}")
            continue
        cells[(ARM[record["design"]], record["instances"])].append(trial(record))
    return cells


def table(name: str, cells: dict) -> dict:
    median = statistics.median
    out = {}
    print(f"\n## {name}\n")
    print("| Arm | N | Blocks | Drain/db (k/s) | Window/db (k/s) | CPU/write (us) | Worst p99 (ms) | Worst p99.9 (ms) | "
          "Longest drain (s) | WA | Device write (MiB/s) | Device busy | Stall | Achieved | Fallbacks | Verified |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    for (arm, n), trials in sorted(cells.items(), key=lambda item: (item[0][1], item[0][0])):
        row = {}
        for key in ("drain", "window", "cpu_us", "p99_ms", "p999_ms", "drain_s", "wa", "dev_mib_s", "dev_busy", "stall",
                    "achieved"):
            values = [t[key] for t in trials if t[key] is not None]
            row[key] = median(values) if values else None
        row["fallbacks"] = sum(t["fallbacks"] for t in trials)
        row["verified"] = all(t["verified"] for t in trials)
        out[(arm, n)] = row
        fmt = lambda v, f: f.format(v) if v is not None else "-"
        print(f"| {arm} | {n} | {len(trials)} | {row['drain'] / 1e3:.0f} | {row['window'] / 1e3:.0f} | {row['cpu_us']:.2f} | "
              f"{row['p99_ms']:.1f} | {row['p999_ms']:.1f} | {row['drain_s']:.1f} | {row['wa']:.2f} | "
              f"{fmt(row['dev_mib_s'], '{:.0f}')} | {fmt(row['dev_busy'], '{:.2f}')} | {row['stall']:.3f} | "
              f"{fmt(row['achieved'], '{:.3f}')} | {row['fallbacks']} | {row['verified']} |")
    return out


def main() -> int:
    directory = Path(sys.argv[1]) if len(sys.argv) > 1 else DATA
    closed = table("Closed loop", load(directory / "e10-closed.jsonl"))
    fixed = table("Fixed load (70% of native's calibrated drain-inclusive rate)", load(directory / "e10-fixed.jsonl"))
    n = 4
    verdict = lambda ok: "supported" if ok else "not supported"
    a = closed[("service-gpu", n)]["cpu_us"] / closed[("native", n)]["cpu_us"]
    print(f"\nY-E10a: CPU/write service-gpu/native at N={n} = {a:.2f} (<= 0.6): {verdict(a <= 0.6)}")
    b = fixed[("service-gpu", n)]["p99_ms"] / fixed[("native", n)]["p99_ms"]
    print(f"Y-E10b: fixed-load worst p99 service-gpu/native at N={n} = {b:.2f} (<= 0.5): {verdict(b <= 0.5)}")
    c = closed[("service-gpu", n)]["drain"] / closed[("native", n)]["drain"]
    print(f"Y-E10c: closed-loop drain/db service-gpu/native at N={n} = {c:.2f} (>= 0.95): {verdict(c >= 0.95)}")
    d = closed[("service-gpu-l0", n)]["wa"] / closed[("service-gpu", n)]["wa"]
    print(f"Y-E10d: closed-loop WA service-gpu-l0/service-gpu at N={n} = {d:.2f} (<= 0.9): {verdict(d <= 0.9)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
