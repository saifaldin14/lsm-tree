"""Pairs each bench row with its enable/disable server-CPU samples and prints per-rep and median numbers."""
import json, statistics, sys
out = sys.argv[1]
rows = [json.loads(l) for l in open(f"{out}/bench.jsonl") if l.startswith("{")]
events = [l.split() for l in open(f"{out}/ctl.log") if l.strip()]
pairs = []
for i in range(0, len(events) - 1, 2):
    assert events[i][0] == "enable" and events[i + 1][0] == "disable", events[i:i + 2]
    pairs.append((float(events[i + 1][2]) - float(events[i][2]), float(events[i + 1][1]) - float(events[i][1])))
assert len(pairs) == len(rows), (len(pairs), len(rows))
G = 1 << 30
result = {"native": [], "remote": []}
for row, (server_cpu, window) in zip(rows, pairs):
    gib = row["input_bytes"] / G
    rec = {"rep": row["repetition"], "match": row["matches_reference"], "input_bytes": row["input_bytes"],
           "wall_s": round(row["wall_seconds"], 3), "window_s": round(window, 3),
           "compaction_thread_cpu_s": row["rocksdb_cpu_seconds"], "client_process_cpu_s": round(row["process_cpu_seconds"], 3),
           "server_cpu_s": round(server_cpu, 2),
           "compaction_thread_cpu_s_per_gib": round(row["rocksdb_cpu_seconds"] / gib, 3),
           "client_process_cpu_s_per_gib": round(row["process_cpu_seconds"] / gib, 3),
           "server_cpu_s_per_gib": round(server_cpu / gib, 3)}
    t = row.get("transform") or {}
    rec["fallbacks"] = t.get("merge_fallbacks")
    rec["built_jobs"] = t.get("merge_built_jobs")
    result["native" if row["mode"] == "native_cpu" else "remote"].append(rec)
    print(row["mode"], json.dumps(rec))
warm = lambda key, mode: statistics.median(r[key] for r in result[mode] if r["rep"] >= 1)
native = warm("compaction_thread_cpu_s_per_gib", "native")
native_proc = warm("client_process_cpu_s_per_gib", "native")
server = warm("server_cpu_s_per_gib", "remote")
summary = {"native_compaction_thread_cpu_s_per_gib": native, "native_process_cpu_s_per_gib": native_proc,
           "server_cpu_s_per_gib": server, "remote_client_process_cpu_s_per_gib": warm("client_process_cpu_s_per_gib", "remote"),
           "server_over_native_thread": round(server / native, 3), "server_over_native_process": round(server / native_proc, 3),
           "all_match": all(r["match"] for m in result.values() for r in m),
           "no_fallbacks": all(r["fallbacks"] == 0 for r in result["remote"]),
           "idle": open(f"{out}/idle.txt").read().strip()}
print("SUMMARY", json.dumps(summary))
