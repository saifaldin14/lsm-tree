"""E11: the shared worker at a fixed load (PREREGISTRATION.md, "The shared worker at a fixed load, E11").

Reads results/data/multiplex/e11/e11.jsonl and prints, per arm and offered rate, the medians over
blocks of: worst-database p99 and p99.9 write latency, worst schedule lag, mean achieved rate,
client CPU per write, longest drain, CPU fallbacks and verification; then the two registered
hypotheses. Run: python3 results/multiplex/analyze_e11.py [path]
"""
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data" / "multiplex" / "e11" / "e11.jsonl"


def trial(record: dict) -> dict:
    results = list(record["results"].values())
    rate = record["rate"]
    return {
        "p99_ms": max(r["write_latency"]["p99_ns"] for r in results) / 1e6,
        "p999_ms": max(r["write_latency"]["p999_ns"] for r in results) / 1e6,
        "lag_ms": max(r["open_loop"]["max_schedule_lag_ms"] for r in results),
        "achieved": statistics.mean(r["throughput"]["ops_per_second"] for r in results) / rate,
        "slowest": min(r["throughput"]["ops_per_second"] for r in results) / rate,
        "cpu_us": statistics.mean(r["ingest_and_compact"]["cpu_microseconds_per_op"] for r in results),
        "drain_s": max(r["ingest_and_compact"]["drain_seconds"] for r in results),
        "fallbacks": sum((r.get("transform") or {}).get("merge_fallbacks") or 0 for r in results),
        "verified": all(r["verification"]["keys"] == r["config"]["records"] for r in results)
                    and all(code == 0 for code in record["exit_codes"].values()),
    }


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DATA
    cells = defaultdict(list)
    for line in path.read_text().splitlines():
        record = json.loads(line)
        cells[(record["design"], record["rate"])].append(trial(record))
    median = statistics.median
    summary = {}
    print("| Arm | Rate/db | Blocks | Worst p99 (ms) | Worst p99.9 (ms) | Max lag (ms) | Achieved | Slowest db | "
          "CPU/write (us) | Longest drain (s) | Fallbacks | Verified |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    for (design, rate), trials in sorted(cells.items(), key=lambda item: (item[0][1], item[0][0])):
        row = {key: median(t[key] for t in trials) for key in ("p99_ms", "p999_ms", "lag_ms", "achieved", "slowest",
                                                                "cpu_us", "drain_s")}
        row["fallbacks"] = sum(t["fallbacks"] for t in trials)
        row["verified"] = all(t["verified"] for t in trials)
        row["p999_each"] = [round(t["p999_ms"], 1) for t in trials]
        summary[(design, rate)] = row
        print(f"| {design} | {rate / 1e3:.0f}k | {len(trials)} | {row['p99_ms']:.1f} | {row['p999_ms']:.1f} "
              f"{row['p999_each']} | {row['lag_ms']:.0f} | {row['achieved']:.3f} | {row['slowest']:.3f} | "
              f"{row['cpu_us']:.2f} | {row['drain_s']:.1f} | {row['fallbacks']} | {row['verified']} |")
    native, shared = summary.get(("native", 360000)), summary.get(("service-fair", 360000))
    if native and shared:
        ratio = shared["p999_ms"] / native["p999_ms"]
        print(f"\nY-E11a: shared/native worst p99.9 at 360k = {shared['p999_ms']:.1f}/{native['p999_ms']:.1f} = "
              f"{ratio:.2f} (supported if <= 0.5): {'supported' if ratio <= 0.5 else 'not supported'}")
    high = summary.get(("service-fair", 560000))
    if high:
        met = high["achieved"] >= 0.98 and high["p999_ms"] < 50
        print(f"Y-E11b: at 560k achieved {high['achieved']:.3f} of offered, worst p99.9 {high['p999_ms']:.1f} ms "
              f"(supported if >= 0.98 and < 50 ms): {'supported' if met else 'not supported'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
