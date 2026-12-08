"""Paper figures 3-7 in one style, from archived, reference-checked runs only.

Reuses the archived data loaders (results/make_figures*.py, results/multiplex/analyze.py,
results/rdma/analyze_r7.py, results/make_readme_figures.py, make_teaser.py) and redraws every figure
with the paper's palette, font and terms ("shared worker", "native RocksDB", "full offload",
"database"). Run from any directory:
    python publish_paper/figures/make_paper_figures.py
Writes paper_placement.pdf, paper_rdma.pdf, paper_engines.pdf, paper_burst.pdf and
paper_workloads.pdf next to this file.
"""
import statistics
import sys
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

HERE = Path(__file__).resolve().parent
RESULTS = HERE.parents[1] / "results"
sys.dont_write_bytecode = True
for path in (RESULTS, RESULTS / "multiplex", RESULTS / "rdma", HERE):
    sys.path.insert(0, str(path))

import analyze  # noqa: E402  (results/multiplex/analyze.py)
import analyze_r7  # noqa: E402
import make_readme_figures  # noqa: E402
import make_teaser  # noqa: E402

OURS, NATIVE, BLUE, GREEN, PINK, INK = "#D55E00", "#4d4d4d", "#0072B2", "#009E73", "#CC79A7", "#1a1a1a"
FULL_WIDTH, COLUMN = 7.0, 3.33
STYLE = {"font.family": "sans-serif", "font.sans-serif": ["DejaVu Sans"], "font.size": 7.5, "axes.spines.top": False, "axes.spines.right": False,
         "axes.linewidth": 0.6, "axes.titlesize": 7.5, "axes.titlelocation": "left", "legend.fontsize": 6.8,
         "legend.frameon": False, "pdf.fonttype": 42, "ps.fonttype": 42, "hatch.linewidth": 0.5}


def save(fig, name):
    fig.savefig(HERE / f"{name}.pdf")
    plt.close(fig)
    print("wrote", name)


def placement():
    codecs = [("none", "No compression"), ("lz4", "LZ4"), ("zstd", "ZSTD")]
    designs = [("native", "Native RocksDB", NATIVE, ""),
               ("sortmerge", "GPU sort/merge", GREEN, "xxx"),
               ("pipeline", "GPU pipeline, CPU compression", PINK, "\\\\\\"),
               ("ours", "Full offload (ours)", OURS, "")]
    values = {codec: make_teaser.load(codec) for codec, _ in codecs}
    fig, ax = plt.subplots(figsize=(COLUMN, 2.3))
    width = 0.2
    for i, (key, label, colour, hatch) in enumerate(designs):
        xs = [c + (i - 1.5) * width for c in range(len(codecs))]
        ax.bar(xs, [values[codec][key] for codec, _ in codecs], width, color=colour, hatch=hatch,
               edgecolor="white", linewidth=0.4, label=label)
    for c, (codec, _) in enumerate(codecs):
        ratio = values[codec]["pipeline"] / values[codec]["ours"]
        top = max(values[codec].values())
        ax.annotate(f"{ratio:.1f}×", (c, top), xytext=(0, 3), textcoords="offset points", ha="center",
                    fontsize=7.5, fontweight="bold", color=INK)
    ax.set_xticks(range(len(codecs)))
    ax.set_xticklabels([label for _, label in codecs])
    ax.set_ylabel("Host CPU-s per GiB")
    ax.set_ylim(0, max(max(v.values()) for v in values.values()) * 1.22)
    handles, names = ax.get_legend_handles_labels()
    fig.legend(handles, names, fontsize=6.2, loc="upper center", ncol=2, bbox_to_anchor=(0.5, 1.0),
               handlelength=1.3, columnspacing=1.0)
    fig.tight_layout(pad=0.3, rect=(0, 0, 1, 0.84))
    save(fig, "paper_placement")


def rdma():
    root = RESULTS / "data" / "rdma" / "r7"
    summary = analyze_r7.summarize(analyze_r7.load(root))
    analyze_r7.summarize_direct(analyze_r7.load(root.parent / "r7-direct" / "out" / "r7"), summary)
    workloads = [(w, t) for w, t in analyze_r7.WORKLOADS if "remote-gpu-rdma" in summary.get(w, {})]
    rows = [("direct-native", "Native RocksDB (local)"), ("direct-cpu-rdma", "Remote CPU worker"),
            ("remote-gpu-rdma", "Shared worker (GPU)")]
    parts = [("native", "Native compaction", NATIVE), ("db", "Client file I/O", "#9e9e9e"),
             ("rdma", "RDMA transfer", BLUE), ("cpu_server", "Remote CPU merge", GREEN),
             ("gpu", "GPU worker", OURS)]
    fig, axes = plt.subplots(1, 2, figsize=(FULL_WIDTH, 2.45), gridspec_kw={"width_ratios": [2.2, 1]})
    time_ax, cpu_ax = axes
    labels, y = [], 0
    seen = set()
    for w, title in workloads:
        for key, name in rows:
            entry = summary[w].get(key)
            if not entry:
                continue
            left = 0.0
            for part, part_label, colour in parts:
                value = entry["parts"].get(part)
                if not value:
                    continue
                time_ax.barh(y, value, 0.7, left=left, color=colour,
                             label=part_label if part not in seen else None)
                seen.add(part)
                left += value
            time_ax.annotate(f"{entry['wall']:.2f} s", (left, y), xytext=(3, 0), textcoords="offset points",
                             va="center", fontsize=6.4, color=INK)
            cpu_ax.barh(y, entry["cpu_gib"], 0.7, color=OURS if key == "remote-gpu-rdma" else
                        (GREEN if key == "direct-cpu-rdma" else NATIVE))
            cpu_ax.annotate(f"{entry['cpu_gib']:.2f}", (entry["cpu_gib"], y), xytext=(3, 0),
                            textcoords="offset points", va="center", fontsize=6.4, color=INK)
            labels.append((y, f"{title}: {name}"))
            y += 1
        y += 0.6
    for ax in axes:
        ax.set_yticks([p for p, _ in labels])
        ax.invert_yaxis()
    time_ax.set_yticklabels([text for _, text in labels], fontsize=6.4)
    cpu_ax.set_yticklabels([])
    time_ax.set_xlabel("Time of one full compaction (s)")
    cpu_ax.set_xlabel("Client CPU-s per GiB of input")
    time_ax.set_title("(a) Where the time goes")
    cpu_ax.set_title("(b) Client CPU")
    handles, names = time_ax.get_legend_handles_labels()
    fig.legend(handles, names, fontsize=6.4, loc="lower center", ncol=len(names), bbox_to_anchor=(0.5, 0.0))
    fig.tight_layout(pad=0.3, w_pad=1.0, rect=(0, 0.07, 1, 1))
    save(fig, "paper_rdma")


def engines():
    summary = analyze.m0()
    ks = sorted(summary)
    fig, ax = plt.subplots(figsize=(COLUMN, 1.75))
    gib = [summary[k]["gib_s"] for k in ks]
    ax.plot(ks, gib, "-D", color=OURS, markersize=3.5, linewidth=1.3, label="Compaction input (GiB/s)")
    for k, v in zip(ks, gib):
        below = k == ks[-1]
        ax.annotate(f"{v:.2f}", (k, v), xytext=(0, -9 if below else 4), textcoords="offset points", ha="center",
                    fontsize=6.4, color=INK)
    ax.set_ylim(0, max(gib) * 1.3)
    ax.set_xticks(ks)
    ax.set_xlabel("GPU engines in the shared worker")
    ax.set_ylabel("Compaction input (GiB/s)")
    memory = ax.twinx()
    memory.spines["right"].set_visible(True)
    memory.plot(ks, [summary[k]["gpu_memory_gib"] for k in ks], ":s", color=BLUE, markersize=3, linewidth=1.0,
                label="Peak GPU memory (GiB)")
    memory.axhline(48, color=BLUE, linewidth=0.6, alpha=0.5)
    memory.annotate("48 GiB device limit", (1, 48), xytext=(0, 2), textcoords="offset points", fontsize=6.0,
                    color=BLUE)
    memory.set_ylim(0, 60)
    memory.set_ylabel("Peak GPU memory (GiB)", color=BLUE)
    lines = ax.get_legend_handles_labels()
    more = memory.get_legend_handles_labels()
    ax.legend(lines[0] + more[0], lines[1] + more[1], fontsize=6.2, loc="lower right")
    fig.tight_layout(pad=0.3)
    save(fig, "paper_engines")


def burst():
    runs = analyze.m4()
    policies = [p for p in ("fifo", "fair") if p in runs]
    fig, axes = plt.subplots(2, len(policies), figsize=(FULL_WIDTH, 2.9), sharex=True, sharey="row",
                             squeeze=False)
    for col, policy in enumerate(policies):
        results = runs[policy][0]
        origin = min(r["ingest_and_compact"]["start_unix"] for r in results)
        top, bottom = axes[0][col], axes[1][col]
        top.plot(*zip(*[(t, v / 1e3) for t, v in analyze.per_second(results[0], origin)]), color=INK,
                 linewidth=0.9, label="Heavy database")
        total = defaultdict(float)
        for index, r in enumerate(results[1:]):
            top.plot(*zip(*[(t, v / 1e3) for t, v in analyze.per_second(r, origin)]), color=OURS, linewidth=0.8,
                     alpha=0.85, label="Light databases" if index == 0 else None)
            for t, v in analyze.per_second(r, origin, "pending_compaction_bytes"):
                total[round(t)] += v / 2**30
        seconds = sorted(total)
        rolling = [(t, statistics.mean(total[u] for u in seconds if t - 10 < u <= t)) for t in seconds if t >= 10]
        bottom.plot(*zip(*rolling), color=OURS, linewidth=1.2)
        start = results[0]["ingest_and_compact"]["start_unix"] - origin
        end = results[0]["ingest_and_compact"]["end_unix"] - origin
        for ax in (top, bottom):
            ax.axvspan(start, end, color="#eeeeee", zorder=0)
        top.set_title(("(a) FIFO" if col == 0 else "(b) Fair queuing") + " scheduling, one engine")
        bottom.set_xlabel("Seconds")
    axes[0][0].set_ylabel("Writes/s (k)")
    axes[1][0].set_ylabel("Light databases'\npending compaction (GiB)")
    fig.legend(*axes[0][0].get_legend_handles_labels(), fontsize=6.6, loc="upper right", ncol=2,
               bbox_to_anchor=(1.0, 1.0))
    fig.tight_layout(pad=0.3, h_pad=0.6, rect=(0, 0, 1, 0.93))
    save(fig, "paper_burst")


def workloads():
    rename = {"Meta's production model, write-heavy": "ZippyDB model, 50% writes (our variant)",
              "Meta's production model, 85% reads": "ZippyDB model as published, 85% reads",
              "Other programs using the database's cores": "Other processes on the database's cores"}
    rows = [row for row in make_readme_figures.workload_rows() if row[2]]
    colours = {"Write-heavy": OURS, "Busy machine": BLUE, "Read-heavy": NATIVE}
    fig, ax = plt.subplots(figsize=(FULL_WIDTH, 2.55))
    y, ticks, group_seen = 0, [], set()
    for group, label, settings in rows:
        for setting, ratio in settings:
            ax.barh(y, ratio, 0.75, color=colours[group], label=group if group not in group_seen else None)
            group_seen.add(group)
            ax.annotate(f"{ratio:.2f}×  {setting}", (ratio, y), xytext=(3, 0), textcoords="offset points",
                        va="center", fontsize=6.2, color=INK)
            ticks.append((y, rename.get(label, label) if setting == settings[0][0] else ""))
            y += 1
        y += 0.4
    ax.axvline(1.0, color=INK, linewidth=0.6)
    ax.set_yticks([t for t, _ in ticks])
    ax.set_yticklabels([text for _, text in ticks], fontsize=6.4)
    ax.invert_yaxis()
    ax.set_xlim(0, 3.1)
    ax.set_xlabel("Throughput relative to native RocksDB (direct offload)")
    ax.legend(fontsize=6.4, loc="lower right")
    fig.tight_layout(pad=0.3)
    save(fig, "paper_workloads")


def main():
    plt.rcParams.update(STYLE)
    placement()
    rdma()
    engines()
    plt.rcParams.update(STYLE)
    burst()
    workloads()


if __name__ == "__main__":
    main()
