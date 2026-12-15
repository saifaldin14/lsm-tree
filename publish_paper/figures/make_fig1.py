"""Figure 1 (right panels): per-database write throughput and GPU utilization as databases
share one remote GPU over RDMA.

Reads only archived, key-verified runs: the M5 capacity runs in results/data/multiplex/m5
(RTX PRO 6000 Blackwell worker, K = 4 engines, four-core databases, medians of three
trials), native RocksDB at 4 and 6 databases in results/data/multiplex/m5-native, and both
designs at 2 databases in results/data/multiplex/m5-n2, run later on the same hosts and builds to
complete M5's curves. Run from any directory:
    python publish_paper/figures/make_fig1.py
"""
import json
import statistics
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent
MULTIPLEX = HERE.parents[1] / "results" / "data" / "multiplex"
DATA = [MULTIPLEX / "m5" / "r9-capacity.jsonl", MULTIPLEX / "m5-native" / "r9-native-4-6.jsonl",
        MULTIPLEX / "m5-n2" / "r9-n2.jsonl"]

SHARED, NATIVE = "#D55E00", "#4d4d4d"
INK = "#1a1a1a"


def load():
    """{(design, N): {"drain_incl": median per-database mean, "gpu": median window GPU %}}."""
    trials = {}
    for line in (line for path in DATA for line in path.read_text().splitlines()):
        record = json.loads(line)
        results = list(record["results"].values())
        if any(code != 0 for code in record["exit_codes"].values()):
            raise SystemExit(f"{record['design']} N={record['instances']} failed")
        if not all(r["verification"]["keys"] == r["config"]["records"] for r in results):
            raise SystemExit(f"{record['design']} N={record['instances']} failed verification")
        gpu = None
        samples = (record.get("gpu_telemetry") or {}).get("samples")
        if samples:
            start = min(r["window"]["start_unix"] for r in results)
            end = max(r["window"]["end_unix"] for r in results)
            gpu = statistics.mean(s[1] for s in samples if start <= s[0] <= end)
        trials.setdefault((record["design"], record["instances"]), []).append({
            "drain_incl": statistics.mean(r["ingest_and_compact"]["ops_per_second"] for r in results),
            "gpu": gpu})
    return {key: {"drain_incl": statistics.median(t["drain_incl"] for t in runs),
                  "gpu": statistics.median(t["gpu"] for t in runs) if runs[0]["gpu"] is not None else None}
            for key, runs in trials.items()}


def main():
    table = load()
    shared = sorted(n for d, n in table if d == "service-fair")
    native = sorted(n for d, n in table if d == "native")
    for key in sorted(table):
        print(key, {k: round(v, 1) if v is not None else None for k, v in table[key].items()})

    plt.rcParams.update({"font.family": "sans-serif", "font.size": 7.5,
                         "axes.spines.top": False, "axes.spines.right": False,
                         "axes.linewidth": 0.6, "pdf.fonttype": 42, "ps.fonttype": 42})
    fig, (ax, gpu_ax) = plt.subplots(1, 2, figsize=(3.75, 1.75), gridspec_kw={"width_ratios": [1.35, 1]})

    ax.plot(shared, [table[("service-fair", n)]["drain_incl"] / 1e3 for n in shared], "-D", color=SHARED,
            markersize=3.5, linewidth=1.3, label="Shared GPU")
    ax.plot(native, [table[("native", n)]["drain_incl"] / 1e3 for n in native], "--s", color=NATIVE,
            markersize=3.5, linewidth=1.1, label="Native RocksDB")
    for n in native:
        if ("service-fair", n) in table:
            gain = table[("service-fair", n)]["drain_incl"] / table[("native", n)]["drain_incl"]
            # Adjacent points (N = 1, 2) would collide: N = 2's label goes below the line.
            below = n == 2
            ax.annotate(f"{gain:.2f}×", (n, table[("service-fair", n)]["drain_incl"] / 1e3),
                        xytext=(0, -5 if below else 4), textcoords="offset points",
                        ha="left" if n == shared[0] else "center", va="top" if below else "bottom",
                        fontsize=6.3, fontweight="bold", color=INK)
    ax.set_ylim(0, 1100)
    ax.set_xlim(0.4, 8.6)
    ax.set_xticks(shared)
    ax.set_xlabel("Databases per GPU")
    ax.set_ylabel("Writes/s per database (k)")
    ax.legend(fontsize=6.5, loc="lower left", frameon=False)
    ax.set_title("(b) Throughput, incl. drain", loc="left", fontsize=7.5, color=INK)

    busy = [table[("service-fair", n)]["gpu"] for n in shared]
    gpu_ax.bar(shared, busy, width=0.8, color=SHARED, alpha=0.35)
    # Utilization law (Section 5): each database adds the utilization one database induces alone.
    one = table[("service-fair", shared[0])]["gpu"]
    xs = [x / 10 for x in range(10, 86)]
    gpu_ax.plot(xs, [min(100.0, x * one) for x in xs], "--", color=INK, linewidth=0.9,
                label=f"Predicted: N × {one:.0f}%")
    gpu_ax.legend(fontsize=6.2, loc="upper left", frameon=False, handlelength=1.6, borderaxespad=0.1)
    for n, value in zip(shared, busy):
        gpu_ax.annotate(f"{value:.0f}%", (n, 3), ha="center", va="bottom", rotation=90, fontsize=6.0, color=INK)
    gpu_ax.set_ylim(0, 125)
    gpu_ax.set_yticks([0, 50, 100])
    gpu_ax.set_xticks(shared)
    gpu_ax.set_xlabel("Databases per GPU")
    gpu_ax.set_ylabel("GPU busy (%)")
    gpu_ax.set_title("(c) GPU utilization", loc="left", fontsize=7.5, color=INK)

    fig.tight_layout(pad=0.3, w_pad=1.0)
    out = HERE / "fig1_capacity.pdf"
    fig.savefig(out)
    print("wrote", out)


if __name__ == "__main__":
    main()
