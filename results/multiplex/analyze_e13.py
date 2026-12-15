"""E13: native RocksDB at equal cost (PREREGISTRATION.md, E13).

Reads results/data/multiplex/e13/{e13a-closed,e13b-fixed,e13c-durable}.jsonl and prints, per file,
design, N and offered rate, medians over blocks of E10's per-trial metrics (analyze_e10.trial)
plus cost per billion writes by Equation 1 (analyze.cost_per_billion: a native database pays its
4 or 8 cores; a shared one its 4 cores plus 1/N of the Blackwell GPU and the worker's 4 cores),
then Y-E13a-d.
Run: python3 results/multiplex/analyze_e13.py [directory]
"""
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze import GPU_HOUR_REMOTE, cost_per_billion  # noqa: E402
from analyze_e10 import trial  # noqa: E402

DATA = Path(__file__).resolve().parents[1] / "data" / "multiplex" / "e13"
KEYS = ("drain", "window", "cpu_us", "p99_ms", "p999_ms", "drain_s", "wa", "dev_busy", "achieved")


def cores(design: str) -> int:
    return 8 if design == "native-8core" else 4


def load(path: Path) -> dict:
    cells = defaultdict(list)
    if not path.exists():
        return {}
    for line in path.read_text().splitlines():
        record = json.loads(line)
        if record.get("guard"):
            print(f"guard event: {path.name} {record['design']} N={record['instances']} {record['guard']}")
            continue
        t = trial(record)
        results = list(record["results"].values())
        t["lag_ms"] = max((r.get("open_loop") or {}).get("max_schedule_lag_ms", 0.0) for r in results)
        cells[(record["design"], record["instances"], record.get("rate"))].append(t)
    return cells


def table(title: str, cells: dict) -> dict:
    out = {}
    if not cells:
        return out
    print(f"\n## {title}\n")
    print("| Design | N | Rate | Blocks | Drain/db (k/s) | Window/db (k/s) | CPU/write (us) | $/B writes | "
          "Slowest p99 (ms) | Slowest p99.9 (ms) | Longest drain (s) | WA | Achieved | Max lag (ms) | "
          "Fallbacks | Verified |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    for (design, n, rate), trials in sorted(cells.items(), key=lambda kv: (kv[0][1], kv[0][2] or 0, kv[0][0])):
        row = {k: statistics.median([t[k] for t in trials if t[k] is not None])
               if any(t[k] is not None for t in trials) else None for k in KEYS + ("lag_ms",)}
        shared = not design.startswith("native")
        row["cost"] = cost_per_billion(row["drain"], cores(design), n, shared, shared, GPU_HOUR_REMOTE)
        row["fallbacks"] = sum(t["fallbacks"] for t in trials)
        row["verified"] = all(t["verified"] for t in trials)
        row["blocks"] = len(trials)
        out[(design, n, rate)] = row
        f = lambda v, spec: format(v, spec) if v is not None else "-"
        print(f"| {design} | {n} | {f(rate, ',')} | {len(trials)} | {row['drain'] / 1e3:.0f} | {row['window'] / 1e3:.0f} | "
              f"{row['cpu_us']:.2f} | {row['cost']:.3f} | {row['p99_ms']:.1f} | {row['p999_ms']:.1f} | "
              f"{row['drain_s']:.1f} | {row['wa']:.2f} | {f(row['achieved'], '.3f')} | {f(row['lag_ms'], '.0f')} | "
              f"{row['fallbacks']} | {row['verified']} |")
    return out


def main() -> int:
    directory = Path(sys.argv[1]) if len(sys.argv) > 1 else DATA
    closed = table("E13a: in memory, closed loop", load(directory / "e13a-closed.jsonl"))
    fixed = table("E13b: in memory, fixed load, N = 6", load(directory / "e13b-fixed.jsonl"))
    durable = table("E13c: durable (system NVMe, WAL on), N = 4", load(directory / "e13c-durable.jsonl"))
    verdict = lambda ok: "supported" if ok else "not supported"
    print()
    if ("service-fair", 6, None) in closed and ("native-8core", 6, None) in closed:
        s, n8 = closed[("service-fair", 6, None)], closed[("native-8core", 6, None)]
        print(f"Y-E13a: drain/db service-fair / native-8core at N = 6 = {s['drain'] / n8['drain']:.3f} "
              f"(>= 1.0): {verdict(s['drain'] >= n8['drain'])}")
        print(f"Y-E13b: $/B service-fair / native-8core at N = 6 = {s['cost'] / n8['cost']:.3f} "
              f"(<= 1.0): {verdict(s['cost'] <= n8['cost'])}")
    if ("service-fair", 6, 360000) in fixed and ("native-8core", 6, 360000) in fixed:
        s, n8 = fixed[("service-fair", 6, 360000)], fixed[("native-8core", 6, 360000)]
        ratio = s["p999_ms"] / n8["p999_ms"]
        print(f"Y-E13c: slowest p99.9 at 360k service-fair / native-8core = {ratio:.3f} (<= 0.5): {verdict(ratio <= 0.5)}")
    if ("service-fair-adaptive-cuts", 4, None) in durable and ("native-8core", 4, None) in durable:
        s, n8 = durable[("service-fair-adaptive-cuts", 4, None)], durable[("native-8core", 4, None)]
        print(f"Y-E13d: durable $/B adaptive-cuts / native-8core at N = 4 = {s['cost'] / n8['cost']:.3f} "
              f"(<= 1.0): {verdict(s['cost'] <= n8['cost'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
