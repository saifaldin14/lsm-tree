"""E15: two database hosts sharing one worker, and isolation over RDMA (PREREGISTRATION.md, E15).

Reads results/data/multiplex/e15/{e15a-sharing,e15b-isolation}.jsonl (rdma_campaign.py r12).
Sharing: per design, medians over blocks of mean drain-inclusive and window writes/s per database,
the mean per host, slowest/fastest window ratio, slowest p99.9, GPU busy in the window and CPU
fallbacks. Isolation: per design, the light databases' worst p99 and p99.9, achieved rate and
schedule lag, and the heavy database's writes/s. Then Y-E15a,b.
Run: python3 results/multiplex/analyze_e15.py [directory]
"""
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data" / "multiplex" / "e15"
median = statistics.median


def records(path: Path) -> list[dict]:
    rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    for record in rows:
        results = record["results"]
        if len(results) != record["instances"] or any(code != 0 for code in record["exit_codes"].values()):
            raise SystemExit(f"{path.name} {record['design']} block {record['repetition']} did not finish")
        if not all(r["verification"]["keys"] == r["config"]["records"] for r in results.values()):
            raise SystemExit(f"{path.name} {record['design']} block {record['repetition']} failed verification")
    return rows


def fallbacks(record: dict) -> int:
    return sum((r.get("transform") or {}).get("merge_fallbacks") or 0 for r in record["results"].values())


def gpu_busy(record: dict) -> float | None:
    samples = (record.get("gpu_telemetry") or {}).get("samples")
    if not samples:
        return None
    results = record["results"].values()
    start = min(r["window"]["start_unix"] for r in results)
    end = max(r["window"]["end_unix"] for r in results)
    inside = [s[1] for s in samples if start <= s[0] <= end]
    return statistics.mean(inside) if inside else None


def sharing(rows: list[dict]) -> dict:
    cells = defaultdict(list)
    for record in rows:
        hosts = defaultdict(list)
        for index, (host, _, _) in enumerate(record["placement"]):
            hosts[host].append(record["results"][f"db{index}"]["ingest_and_compact"]["ops_per_second"])
        results = list(record["results"].values())
        window = [r["throughput"]["ops_per_second"] for r in results]
        cells[record["design"]].append({
            "drain": statistics.mean(r["ingest_and_compact"]["ops_per_second"] for r in results),
            "window": statistics.mean(window), "slowest_share": min(window) / max(window),
            "p999_ms": max(r["write_latency"]["p999_ns"] for r in results) / 1e6,
            "hosts": {host: statistics.mean(values) for host, values in hosts.items()},
            "gpu": gpu_busy(record), "fallbacks": fallbacks(record)})
    print("\n## E15a: sharing across database hosts\n")
    print("| Design | Blocks | Drain/db (k/s) | Window/db (k/s) | Per host, drain (k/s) | Slowest/fastest | "
          "Slowest p99.9 (ms) | GPU busy | Fallbacks |")
    print("|---|---:|---:|---:|---|---:|---:|---:|---:|")
    out = {}
    for design, trials in sorted(cells.items()):
        hosts = {h: median([t["hosts"][h] for t in trials]) for h in trials[0]["hosts"]}
        gpu = [t["gpu"] for t in trials if t["gpu"] is not None]
        row = {key: median([t[key] for t in trials]) for key in ("drain", "window", "slowest_share", "p999_ms")}
        row.update(gpu=median(gpu) if gpu else None, fallbacks=sum(t["fallbacks"] for t in trials))
        out[design] = row
        host_text = ", ".join(f"{h} {v / 1e3:.0f}" for h, v in sorted(hosts.items()))
        print(f"| {design} | {len(trials)} | {row['drain'] / 1e3:.0f} | {row['window'] / 1e3:.0f} | {host_text} | "
              f"{row['slowest_share']:.3f} | {row['p999_ms']:.1f} | "
              f"{'-' if row['gpu'] is None else format(row['gpu'], '.0f') + '%'} | {row['fallbacks']} |")
    return out


def isolation(rows: list[dict]) -> dict:
    cells = defaultdict(list)
    for record in rows:
        light, heavy = [], []
        for index, (_, _, rate) in enumerate(record["placement"]):
            (light if rate else heavy).append(record["results"][f"db{index}"])
        cells[record["design"]].append({
            "p99_ms": max(r["write_latency"]["p99_ns"] for r in light) / 1e6,
            "p999_ms": max(r["write_latency"]["p999_ns"] for r in light) / 1e6,
            "achieved": min(r["throughput"]["ops_per_second"] / r["open_loop"]["rate"] for r in light),
            "lag_ms": max(r["open_loop"]["max_schedule_lag_ms"] for r in light),
            "heavy": heavy[0]["throughput"]["ops_per_second"] if heavy else None,
            "fallbacks": fallbacks(record)})
    print("\n## E15b: isolation over RDMA (K = 1)\n")
    print("| Design | Blocks | Light worst p99 (ms) | Light worst p99.9 (ms) | Light achieved (min) | Max lag (ms) | "
          "Heavy window (k/s) | Fallbacks |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|")
    out = {}
    for design, trials in sorted(cells.items()):
        heavy = [t["heavy"] for t in trials if t["heavy"] is not None]
        row = {key: median([t[key] for t in trials]) for key in ("p99_ms", "p999_ms", "achieved", "lag_ms")}
        row.update(heavy=median(heavy) if heavy else None, fallbacks=sum(t["fallbacks"] for t in trials))
        out[design] = row
        print(f"| {design} | {len(trials)} | {row['p99_ms']:.1f} | {row['p999_ms']:.1f} | {row['achieved']:.3f} | "
              f"{row['lag_ms']:.0f} | {'-' if row['heavy'] is None else format(row['heavy'] / 1e3, '.0f')} | "
              f"{row['fallbacks']} |")
    return out


def main() -> int:
    directory = Path(sys.argv[1]) if len(sys.argv) > 1 else DATA
    share = sharing(records(directory / "e15a-sharing.jsonl"))
    iso = isolation(records(directory / "e15b-isolation.jsonl"))
    verdict = lambda ok: "supported" if ok else "not supported"
    print()
    if {"service-1host", "service-2host"} <= set(share):
        one, two = share["service-1host"], share["service-2host"]
        ratio = two["drain"] / one["drain"]
        ok = abs(ratio - 1) <= 0.05 and two["fallbacks"] == 0 and two["slowest_share"] >= 0.9
        print(f"Y-E15a: 2-host / 1-host drain/db = {ratio:.3f}, fallbacks {two['fallbacks']}, slowest/fastest "
              f"{two['slowest_share']:.3f}: {verdict(ok)}")
    if {"iso-fair", "iso-solo"} <= set(iso):
        ratio = iso["iso-fair"]["p999_ms"] / iso["iso-solo"]["p999_ms"]
        print(f"Y-E15b: light worst p99.9 fair / solo = {ratio:.2f} (<= 1.5): {verdict(ratio <= 1.5)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
