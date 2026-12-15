"""Exit 0 if every record in the given JSONL files finished: every database exited 0, verified all
its keys, and no service arm fell back to the CPU; prints one line per file."""
import json, sys
ok = True
for path in sys.argv[1:]:
    rows = [json.loads(line) for line in open(path)]
    bad = []
    for r in rows:
        res = r["results"]
        fine = (bool(r.get("exit_codes")) and all(c == 0 for c in r["exit_codes"].values())
                and len(res) == r["instances"]
                and all(x["verification"]["keys"] == x["config"]["records"] for x in res.values())
                and sum((x.get("transform") or {}).get("merge_fallbacks") or 0 for x in res.values()) == 0
                and not r.get("guard"))
        if not fine:
            bad.append(f"{r.get('design')} rep {r.get('repetition')}")
    print(f"{path}: {len(rows)} records, bad {bad}")
    ok = ok and bool(rows) and not bad
sys.exit(0 if ok else 1)
