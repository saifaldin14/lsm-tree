"""Exit 0 if the amended E9 gates pass in the given output: gate 2 merge-thread ratio <= 1.15 for
all three workloads; gate 3 median input GiB/s at K = 4 and 8 at least 0.8K times K = 1's."""
import json, statistics, sys
rows = [json.loads(line) for line in open(sys.argv[1]) if line.startswith("{")]
g2 = [r for r in rows if r.get("gate") == 2]
g3 = [r for r in rows if "input_gib_per_second" in r]
ok2 = len(g2) == 3 and all(r["merge_thread_passes"] for r in g2)
by_k = {}
for r in g3:
    by_k.setdefault(r.get("engines"), []).append(r["input_gib_per_second"])
med = {k: statistics.median(v) for k, v in by_k.items()}
ok3 = all(k in med for k in (1, 4, 8)) and med[4] >= 3.2 * med[1] and med[8] >= 6.4 * med[1]
print("gate 2", [(r["codec"], r["value_bytes"], round(r["merge_thread_ratio"], 3), round(r["ratio"], 3)) for r in g2], ok2)
print("gate 3", {k: round(v, 3) for k, v in med.items()}, ok3)
sys.exit(0 if ok2 and ok3 else 1)
