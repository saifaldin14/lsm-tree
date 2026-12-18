"""E19: large (16-core) databases sharing one GPU (PREREGISTRATION.md, E19).

Reads results/data/multiplex/e19/e19-main.jsonl and prints, per design and N, medians over blocks of
E10's per-trial metrics plus GPU busy and worker input (analyze_e16.extras) and cost per billion writes
by Equation 1 (a native database pays its 16 or 32 cores; a shared one its 16 cores plus 1/N of the
Blackwell GPU and the worker's 4 cores); then Y-E19a-c and break-even GPU prices.
Run: python3 results/multiplex/analyze_e19.py [directory]
"""
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze import CORE_HOUR, GPU_HOUR_REMOTE, SERVER_CORES, cost_per_billion  # noqa: E402
from analyze_e10 import trial  # noqa: E402
from analyze_e16 import extras  # noqa: E402

DATA = Path(__file__).resolve().parents[1] / "data" / "multiplex" / "e19"
SHARED_CORES = 16
KEYS = ("drain", "window", "cpu_us", "p999_ms", "drain_s", "wa", "gpu", "input_gib_s")


def cores(design: str) -> int:
    return int(design[7:-4]) if design.startswith("native-") else SHARED_CORES


def main() -> int:
    directory = Path(sys.argv[1]) if len(sys.argv) > 1 else DATA
    cells = defaultdict(list)
    for line in (directory / "e19-main.jsonl").read_text().splitlines():
        record = json.loads(line)
        if record.get("guard"):
            print(f"guard event: {record['design']} N={record['instances']} {record['guard']}")
            continue
        t = trial(record)
        t.update(extras(record))
        cells[(record["design"], record["instances"])].append(t)
    rows = {}
    f = lambda v, spec: format(v, spec) if v is not None else "-"
    print("| Design | N | Blocks | Drain/db (k/s) | Window/db (k/s) | $/B writes | CPU/write (us) | Slowest p99.9 (ms) | "
          "Longest drain (s) | WA | GPU busy | Input (GiB/s) | Fallbacks | Verified |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    for (design, n), trials in sorted(cells.items()):
        row = {k: statistics.median([t[k] for t in trials if t[k] is not None])
               if any(t[k] is not None for t in trials) else None for k in KEYS}
        shared = not design.startswith("native")
        row["cost"] = cost_per_billion(row["drain"], cores(design), n, shared, shared, GPU_HOUR_REMOTE)
        row["fallbacks"] = sum(t["fallbacks"] for t in trials)
        row["verified"] = all(t["verified"] for t in trials)
        rows[(design, n)] = row
        print(f"| {design} | {n} | {len(trials)} | {row['drain'] / 1e3:.0f} | {row['window'] / 1e3:.0f} | {row['cost']:.3f} | "
              f"{row['cpu_us']:.2f} | {row['p999_ms']:.1f} | {row['drain_s']:.1f} | {row['wa']:.2f} | "
              f"{f(row['gpu'], '.0f')} | {f(row['input_gib_s'], '.2f')} | {row['fallbacks']} | {row['verified']} |")
    verdict = lambda ok: "supported" if ok else "not supported"
    print()
    shared = {n: rows[("service-fair", n)] for n in (2, 3) if ("service-fair", n) in rows}
    n32 = rows.get(("native-32core", 1))
    n16 = [rows[("native-16core", n)] for n in (2, 3) if ("native-16core", n) in rows]
    if shared and n32:
        best_n, best = min(shared.items(), key=lambda kv: kv[1]["cost"])
        print(f"Y-E19a: lowest shared (N={best_n}) ${best['cost']:.3f} / native-32core ${n32['cost']:.3f} = "
              f"{best['cost'] / n32['cost']:.3f} (<= 1.0): {verdict(best['cost'] <= n32['cost'])}")
        if n16:
            low16 = min(r["cost"] for r in n16)
            print(f"Y-E19b: lowest shared ${best['cost']:.3f} / lowest native-16core ${low16:.3f} = "
                  f"{best['cost'] / low16:.3f} (<= 1.0): {verdict(best['cost'] <= low16)}")
        if 2 in shared:
            ratio = shared[2]["drain"] / n32["drain"]
            print(f"Y-E19c: drain/db shared N=2 / native-32core = {ratio:.3f} (>= 1.0): {verdict(ratio >= 1.0)}")
        for n, r in sorted(shared.items()):
            for name, target in (("native-32core", n32["cost"]), ("native-16core", min(x["cost"] for x in n16) if n16 else None)):
                if target is None:
                    continue
                hourly = target * r["drain"] * 3600 / 1e9
                gpu = n * (hourly - SHARED_CORES * CORE_HOUR) - SERVER_CORES * CORE_HOUR
                print(f"break-even GPU price, shared N={n} against {name}: ${gpu:.2f}/h (model ${GPU_HOUR_REMOTE:.2f}/h)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
