"""E4: failure of the shared service (PREREGISTRATION.md, "Failure of the shared service, E4").

Reads results/data/rdma/e4/r10-failure.jsonl. Per block: exit codes and verification of every
database (Y-E4a); summed writes/s during the outage, measurement seconds 60-120, against native in
the same seconds (Y-E4b); recovery time, seconds from the restart until the 5-second moving average of
summed writes/s is back to 90% of its mean over measurement seconds 30-60 (Y-E4c). Timeline seconds
count from database start, so measurement second m is timeline second warm-up + m.
Run: python3 results/rdma/analyze_e4.py [path]
"""
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data" / "rdma" / "e4" / "r10-failure.jsonl"
WARMUP = 30


def summed(record: dict) -> dict:
    """{timeline second: summed ops of every database that reported a timeline}."""
    total = defaultdict(float)
    for result in record["results"].values():
        for point in result.get("timeline") or []:
            total[point["second"]] += point["ops"]
    return total


def mean_over(series: dict, first: int, last: int) -> float:
    return statistics.mean(series.get(s, 0.0) for s in range(first, last + 1))


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DATA
    blocks = defaultdict(dict)
    for line in path.read_text().splitlines():
        record = json.loads(line)
        blocks[record["repetition"]][record["design"]] = record
    outage, recovery, safe = [], [], []
    for block, arms in sorted(blocks.items()):
        kill, native = arms["service-kill"], arms["native"]
        reported = len(kill["results"])
        ok = all(code == 0 for code in kill["exit_codes"].values()) and reported == kill["instances"] and all(
            r["verification"]["keys"] == r["config"]["records"] for r in kill["results"].values())
        safe.append(ok)
        failure = kill["failure"]
        offset = failure["killed_unix"] - kill["databases_started_unix"]
        series, base = summed(kill), summed(native)
        ratio = mean_over(series, WARMUP + 61, WARMUP + 120) / mean_over(base, WARMUP + 61, WARMUP + 120)
        outage.append(ratio)
        before = mean_over(series, WARMUP + 31, WARMUP + 60)
        restart = WARMUP + 120
        seconds = sorted(series)
        recovered = None
        for s in seconds:
            if s < restart + 4:
                continue
            window = [series.get(t, 0.0) for t in range(s - 4, s + 1)]
            if statistics.mean(window) >= 0.9 * before:
                recovered = s - restart
                break
        recovery.append(recovered)
        fallbacks = [((r.get("transform") or {}).get("merge_fallbacks") or 0) for r in kill["results"].values()]
        print(f"block {block}: kill at database second {offset:.1f}; databases reported {reported}/{kill['instances']}, "
              f"exits {kill['exit_codes']}, safe {ok}; errors {list(kill['errors'].values())}")
        print(f"  outage writes/s (summed over reporting databases) / native = {ratio:.2f}; "
              f"recovery {recovered} s; fallbacks per database {fallbacks}")
    print(f"\nY-E4a (every database exits normally and verifies): "
          f"{'supported' if all(safe) else 'not supported'} ({sum(safe)}/{len(safe)} blocks)")
    print(f"Y-E4b (outage >= 0.7x native): median {statistics.median(outage):.2f} -> "
          f"{'supported' if statistics.median(outage) >= 0.7 else 'not supported'} "
          f"(failed databases contribute only the seconds they reported)")
    valid = [r for r in recovery if r is not None]
    print(f"Y-E4c (recovery <= 30 s): per block {recovery}, median "
          f"{statistics.median(valid) if valid else None} -> "
          f"{'supported' if valid and len(valid) == len(recovery) and statistics.median(valid) <= 30 else 'not supported'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
