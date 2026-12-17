"""E16: equal cost with equal tuning at the GPU's capacity (PREREGISTRATION.md, E16).

Reads results/data/multiplex/e16/: e16-tune-t{4,8,16,24}.jsonl (phase 1, one block) and
e16-main.jsonl (phase 2, three blocks). Prints medians over blocks of E10's per-trial metrics
(analyze_e10.trial) plus cost per billion writes by Equation 1 (as E13), GPU utilisation inside the
measurement window and the worker's compaction input in GiB/s; applies the registered trigger
selection rule to phase 1; then Y-E16a and Y-E16b and, for each shared cell, the GPU price at which
its cost per write equals the cheapest native cell's.
Run: python3 results/multiplex/analyze_e16.py [directory]
"""
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze import CORE_HOUR, GPU_HOUR_REMOTE, SERVER_CORES, cost_per_billion  # noqa: E402
from analyze_e10 import trial  # noqa: E402

DATA = Path(__file__).resolve().parents[1] / "data" / "multiplex" / "e16"
TRIGGERS = (4, 8, 16, 24)


def cores(design: str) -> int:
    return 8 if design == "native-8core" else 4


def extras(record: dict) -> dict:
    results = list(record["results"].values())
    start = min(r["window"]["start_unix"] for r in results)
    end = max(r["window"]["end_unix"] for r in results)
    samples = (record.get("gpu_telemetry") or {}).get("samples") or []
    inside = [s[1] for s in samples if start <= s[0] <= end]
    span = max(r["ingest_and_compact"]["seconds"] for r in results)
    server = record.get("server_statistics") or {}
    return {"gpu": statistics.mean(inside) if inside else None,
            "input_gib_s": server["merge_input_bytes"] / 2**30 / span if server.get("merge_input_bytes") else None}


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
        t.update(extras(record))
        t["trigger"] = record["flags"].get("l0-trigger")
        cells[(record["design"], record["instances"], t["trigger"])].append(t)
    return cells


def summarize(cells: dict) -> dict:
    out = {}
    for (design, n, trigger), trials in cells.items():
        keys = ("drain", "window", "cpu_us", "p999_ms", "drain_s", "wa", "gpu", "input_gib_s")
        row = {k: statistics.median([t[k] for t in trials if t[k] is not None])
               if any(t[k] is not None for t in trials) else None for k in keys}
        shared = not design.startswith("native")
        row["cost"] = cost_per_billion(row["drain"], cores(design), n, shared, shared, GPU_HOUR_REMOTE)
        row["fallbacks"] = sum(t["fallbacks"] for t in trials)
        row["verified"] = all(t["verified"] for t in trials)
        row["blocks"] = len(trials)
        out[(design, n, trigger)] = row
    return out


def print_table(title: str, rows: dict) -> None:
    if not rows:
        return
    f = lambda v, spec: format(v, spec) if v is not None else "-"
    print(f"\n## {title}\n")
    print("| Design | N | Trigger | Blocks | Drain/db (k/s) | Window/db (k/s) | $/B writes | CPU/write (us) | "
          "Slowest p99.9 (ms) | Longest drain (s) | WA | GPU busy | Input (GiB/s) | Fallbacks | Verified |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    for (design, n, trigger), r in sorted(rows.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2] or 0)):
        print(f"| {design} | {n} | {trigger} | {r['blocks']} | {r['drain'] / 1e3:.0f} | {r['window'] / 1e3:.0f} | "
              f"{r['cost']:.3f} | {r['cpu_us']:.2f} | {r['p999_ms']:.1f} | {r['drain_s']:.1f} | {r['wa']:.2f} | "
              f"{f(r['gpu'], '.0f')} | {f(r['input_gib_s'], '.2f')} | {r['fallbacks']} | {r['verified']} |")


def select(tuning: dict) -> dict:
    """Registered rule: lowest cost per billion writes; a smaller trigger within 2% of it wins."""
    chosen = {}
    for design in sorted({d for d, _, _ in tuning}):
        costs = {t: r["cost"] for (d, _, t), r in tuning.items() if d == design}
        best = min(costs.values())
        chosen[design] = min(t for t, c in costs.items() if c <= best * 1.02)
        print(f"selection {design}: costs {{{', '.join(f'{t}: {c:.4f}' for t, c in sorted(costs.items()))}}} "
              f"-> T = {chosen[design]}")
    return chosen


def break_even_gpu(drain: float, n: int, target_cost: float) -> float:
    """GPU $/h at which a shared database at this drain rate costs target_cost per billion writes."""
    hourly = target_cost * drain * 3600 / 1e9
    return n * (hourly - cores("service-fair") * CORE_HOUR) - SERVER_CORES * CORE_HOUR


def main() -> int:
    directory = Path(sys.argv[1]) if len(sys.argv) > 1 else DATA
    tune_cells = {}
    for t in TRIGGERS:
        tune_cells.update(load(directory / f"e16-tune-t{t}.jsonl"))
    tuning = summarize(tune_cells)
    print_table("E16 phase 1: tuning (1 block)", tuning)
    if tuning:
        print()
        select(tuning)
    main_rows = summarize(load(directory / "e16-main.jsonl"))
    print_table("E16 phase 2: main (medians over blocks)", main_rows)
    if not main_rows:
        return 0
    verdict = lambda ok: "supported" if ok else "not supported"
    print()
    pick = lambda design, n: next((r for (d, m, _), r in main_rows.items() if d == design and m == n), None)
    s10, n8 = pick("service-fair", 10), pick("native-8core", 6)
    if s10 and n8:
        print(f"Y-E16a: drain/db service-fair N=10 / native-8core N=6 = {s10['drain'] / n8['drain']:.3f} (>= 1.0): "
              f"{verdict(s10['drain'] >= n8['drain'])}")
    shared = {k: r for k, r in main_rows.items() if not k[0].startswith("native")}
    native = {k: r for k, r in main_rows.items() if k[0].startswith("native")}
    if shared and native:
        (sk, sbest), (nk, nbest) = min(shared.items(), key=lambda kv: kv[1]["cost"]), min(native.items(), key=lambda kv: kv[1]["cost"])
        print(f"Y-E16b: lowest shared {sk[0]} N={sk[1]} ${sbest['cost']:.3f} / lowest native {nk[0]} N={nk[1]} "
              f"${nbest['cost']:.3f} = {sbest['cost'] / nbest['cost']:.3f} (<= 1.0): {verdict(sbest['cost'] <= nbest['cost'])}")
        for (d, n, t), r in sorted(shared.items(), key=lambda kv: kv[0][1]):
            print(f"break-even GPU price, {d} N={n}: ${break_even_gpu(r['drain'], n, nbest['cost']):.2f}/h "
                  f"(model ${GPU_HOUR_REMOTE:.2f}/h)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
