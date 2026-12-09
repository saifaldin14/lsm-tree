"""E12: aligned file cuts and an adaptive level-0 trigger against E10's throughput loss
(PREREGISTRATION.md, E12; N = 4 on pyke's shared system NVMe, E10's settings).

Reads results/data/multiplex/e12/e12-closed.jsonl and e12-fixed.jsonl and prints the E10 table
(analyze_e10.py) per load mode and arm, the adaptive arms' seconds at each level-0 trigger in the
measurement window (manipulation check), then Y-E12a-d.
Run: python3 results/multiplex/analyze_e12.py [directory]
"""
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze_e10 import table, trial  # noqa: E402

DATA = Path(__file__).resolve().parents[1] / "data" / "multiplex" / "e12"
N = 4


def window_share_at(result: dict, trigger: int) -> float | None:
    """Fraction of the measurement window's seconds spent at the given level-0 trigger."""
    adaptive = result.get("adaptive_l0") or {}
    if not adaptive.get("enabled"):
        return None
    config = result["config"]
    warmup, duration = config["warmup_seconds"], config["duration_seconds"]
    base = adaptive["changes"][0]["from"] if adaptive["changes"] else None
    if base is None:
        # Never changed: the trigger stayed at its base for the whole run.
        return 0.0 if trigger != (config.get("l0_trigger") or 4) else 1.0
    changes = sorted((c["second"], c["to"]) for c in adaptive["changes"])
    at = 0
    for second in range(warmup + 1, warmup + duration + 1):
        current = base
        for changed, to in changes:
            if changed <= second:
                current = to
        at += current == trigger
    return at / duration


def load(path: Path) -> tuple[dict, dict]:
    cells, shares = defaultdict(list), defaultdict(list)
    for line in path.read_text().splitlines():
        record = json.loads(line)
        if record.get("guard"):
            print(f"guard event: {path.name} {record['design']} N={record['instances']} {record['guard']}")
            continue
        cells[(record["design"], record["instances"])].append(trial(record))
        for result in record["results"].values():
            share = window_share_at(result, 16)
            if share is not None:
                shares[record["design"]].append(share)
    return cells, shares


def main() -> int:
    directory = Path(sys.argv[1]) if len(sys.argv) > 1 else DATA
    closed_cells, closed_shares = load(directory / "e12-closed.jsonl")
    fixed_cells, fixed_shares = load(directory / "e12-fixed.jsonl")
    closed = table("Closed loop", closed_cells)
    fixed = table("Fixed load (305k writes/s per database, E10's N = 4 rate)", fixed_cells)
    print("\n## Adaptive trigger: share of the window at trigger 16 (per database)\n")
    for mode, shares in (("closed", closed_shares), ("fixed", fixed_shares)):
        for design, values in sorted(shares.items()):
            print(f"- {mode} {design}: median {statistics.median(values):.2f}, min {min(values):.2f}, "
                  f"max {max(values):.2f} over {len(values)} databases")
    verdict = lambda ok: "supported" if ok else "not supported"
    native, best = closed[("native", N)], closed[("service-fair-adaptive-cuts", N)]
    a = closed[("service-fair-cuts", N)]["wa"] / closed[("service-fair-nocuts", N)]["wa"]
    print(f"\nY-E12a: closed-loop WA cuts/nocuts = {a:.3f} (<= 0.97): {verdict(a <= 0.97)}")
    b = best["drain"] / native["drain"]
    print(f"Y-E12b: closed-loop drain/db adaptive-cuts/native = {b:.3f} (>= 0.95): {verdict(b >= 0.95)}")
    c = best["cpu_us"] / native["cpu_us"]
    print(f"Y-E12c: closed-loop CPU/write adaptive-cuts/native = {c:.3f} (<= 0.6): {verdict(c <= 0.6)}")
    d = fixed[("service-fair-adaptive-cuts", N)]["p99_ms"] / fixed[("native", N)]["p99_ms"]
    print(f"Y-E12d: fixed-load worst p99 adaptive-cuts/native = {d:.3f} (<= 0.5): {verdict(d <= 0.5)}")
    for design in ("service-fair-nocuts", "service-fair-cuts", "service-fair-adaptive-nocuts", "service-fair-l0-16"):
        if (design, N) in closed:
            print(f"closed-loop drain/db {design}/native = {closed[(design, N)]['drain'] / native['drain']:.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
