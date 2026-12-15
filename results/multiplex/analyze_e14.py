"""E14: the durable-storage curve at 1 and 2 databases on the fixed code, and the in-memory N = 8
check on the current code (PREREGISTRATION.md, E14).

Reads results/data/multiplex/e14/{e14a-closed,e14a-fixed,e14b-memory}.jsonl and prints the E13
table (analyze_e13.table) for each, then Y-E14a,b. M5's N = 8 ratio is recomputed from
results/data/multiplex/m5/r9-capacity.jsonl.
Run: python3 results/multiplex/analyze_e14.py [directory]
"""
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze_e13 import load, table  # noqa: E402

HERE = Path(__file__).resolve().parent
DATA = HERE.parents[0] / "data" / "multiplex" / "e14"
M5 = HERE.parents[0] / "data" / "multiplex" / "m5" / "r9-capacity.jsonl"


def main() -> int:
    directory = Path(sys.argv[1]) if len(sys.argv) > 1 else DATA
    closed = table("E14a: durable, closed loop", load(directory / "e14a-closed.jsonl"))
    table("E14a: durable, fixed load", load(directory / "e14a-fixed.jsonl"))
    memory = table("E14b: in memory, N = 8, current code", load(directory / "e14b-memory.jsonl"))
    verdict = lambda ok: "supported" if ok else "not supported"
    print()
    ratios = {}
    for n in (1, 2):
        if ("service-fair-adaptive-cuts", n, None) in closed and ("native", n, None) in closed:
            ratios[n] = closed[("service-fair-adaptive-cuts", n, None)]["drain"] / closed[("native", n, None)]["drain"]
            print(f"durable drain/db adaptive-cuts / native at N = {n}: {ratios[n]:.3f}")
    if len(ratios) == 2:
        print(f"Y-E14a: >= 1.2 at N = 1 and >= 1.0 at N = 2: {verdict(ratios[1] >= 1.2 and ratios[2] >= 1.0)}")
    m5 = load(M5)
    m5_ratio = (statistics.median(t["drain"] for t in m5[("service-fair", 8, None)]) /
                statistics.median(t["drain"] for t in m5[("native", 8, None)]))
    if ("service-fair", 8, None) in memory and ("native", 8, None) in memory:
        ratio = memory[("service-fair", 8, None)]["drain"] / memory[("native", 8, None)]["drain"]
        print(f"Y-E14b: in-memory N = 8 ratio {ratio:.3f} against M5's {m5_ratio:.3f} (within 5%): "
              f"{verdict(abs(ratio / m5_ratio - 1) <= 0.05)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
