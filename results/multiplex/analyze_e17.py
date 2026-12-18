"""E17: reads under a large level 0, YCSB A and B at triggers 4, 8 and 24 (PREREGISTRATION.md, E17).

Reads results/data/multiplex/e17/e17-{a,b}-t{T}-b{block}.jsonl and prints, per workload, trigger and
design, medians over blocks of: drain-inclusive operations/s per database, cost per billion
operations (Equation 1, as E16), read p50 and p99 (mean over the databases), slowest write p99.9,
client CPU per operation, write amplification and GPU busy; then Y-E17a-c.
Run: python3 results/multiplex/analyze_e17.py [directory]
"""
import json
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze import GPU_HOUR_REMOTE, cost_per_billion  # noqa: E402
from analyze_e10 import trial  # noqa: E402
from analyze_e16 import extras  # noqa: E402

DATA = Path(__file__).resolve().parents[1] / "data" / "multiplex" / "e17"
NAME = re.compile(r"e17-([ab])-t(\d+)-b(\d+)\.jsonl")
KEYS = ("drain", "cost", "read_p50_us", "read_p99_us", "p999_ms", "cpu_us", "wa", "gpu")


def load(directory: Path) -> dict:
    cells = defaultdict(list)
    for path in sorted(directory.glob("e17-*-t*-b*.jsonl")):
        workload, trigger, _ = NAME.fullmatch(path.name).groups()
        for line in path.read_text().splitlines():
            record = json.loads(line)
            if record.get("guard"):
                print(f"guard event: {path.name} {record['design']} {record['guard']}")
                continue
            t = trial(record)
            t.update(extras(record))
            results = list(record["results"].values())
            t["read_p50_us"] = statistics.mean(r["read_latency"]["p50_ns"] for r in results) / 1e3
            t["read_p99_us"] = statistics.mean(r["read_latency"]["p99_ns"] for r in results) / 1e3
            shared = not record["design"].startswith("native")
            t["cost"] = cost_per_billion(t["drain"], 4, record["instances"], shared, shared, GPU_HOUR_REMOTE)
            cells[(workload, int(trigger), record["design"])].append(t)
    return cells


def main() -> int:
    directory = Path(sys.argv[1]) if len(sys.argv) > 1 else DATA
    cells = load(directory)
    if not cells:
        print("no E17 data")
        return 0
    rows = {}
    print("| YCSB | Trigger | Design | Blocks | Ops/s per db (k) | $/B ops | Read p50 (us) | Read p99 (us) | "
          "Slowest write p99.9 (ms) | CPU/op (us) | WA | GPU busy | Fallbacks | Verified |")
    print("|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    for key, trials in sorted(cells.items()):
        row = {k: statistics.median([t[k] for t in trials if t.get(k) is not None])
               if any(t.get(k) is not None for t in trials) else None for k in KEYS}
        row["fallbacks"] = sum(t["fallbacks"] for t in trials)
        row["verified"] = all(t["verified"] for t in trials)
        rows[key] = row
        f = lambda v, spec: format(v, spec) if v is not None else "-"
        print(f"| {key[0].upper()} | {key[1]} | {key[2]} | {len(trials)} | {row['drain'] / 1e3:.0f} | {row['cost']:.3f} | "
              f"{row['read_p50_us']:.1f} | {row['read_p99_us']:.1f} | {row['p999_ms']:.1f} | {row['cpu_us']:.2f} | "
              f"{row['wa']:.2f} | {f(row['gpu'], '.0f')} | {row['fallbacks']} | {row['verified']} |")
    verdict = lambda ok: "supported" if ok else "not supported"
    print()
    for workload, name in (("a", "Y-E17a"), ("b", "Y-E17c")):
        low, high = rows.get((workload, 4, "native")), rows.get((workload, 24, "native"))
        if low and high:
            ratio = high["read_p99_us"] / low["read_p99_us"]
            print(f"{name}: YCSB {workload.upper()} native read p99 T=24 / T=4 = {ratio:.3f} (>= 1.2): {verdict(ratio >= 1.2)}")
    shared, native = rows.get(("a", 4, "service-fair")), rows.get(("a", 4, "native"))
    if shared and native:
        ratio = shared["cost"] / native["cost"]
        print(f"Y-E17b: YCSB A T=4 $/B ops service-fair / native = {ratio:.3f} (<= 1.15): {verdict(ratio <= 1.15)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
