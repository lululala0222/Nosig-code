#!/usr/bin/env python3
"""Summarize successful frozen-satellite JSONL runs without equating event models."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import statistics


def summarize(paths):
    groups = defaultdict(list)
    for path in paths:
        for line in path.read_text().splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("status") == "failed":
                continue
            extra = row.get("extra", {})
            external = row["engine"] == "sequence-parallel"
            partition = extra.get("partition", "legacy-contiguous") if external else row["sched"]
            calendar = extra.get("channel_calendar", "native") if external else "n/a"
            mapping = extra.get("snapshot_mapping_version", 1) if external else 0
            key = (row["mode"], row["sim_time_s"], row["engine"], row["threads"], partition, calendar, mapping)
            groups[key].append(row)
    result = []
    for key, rows in sorted(groups.items()):
        mode, horizon, engine, threads, partition, calendar, mapping = key
        external = engine == "sequence-parallel"
        pair_counts = [r["extra"]["delivered_pairs"] if external else r["metrics"]["counts"]["delivered_pairs"] for r in rows]
        finalized = [] if external else [r["metrics"]["counts"]["finalized_pairs"] for r in rows]
        fidelity = [(r["extra"].get("fidelity_protocol_mean") if external else
                     r["metrics"]["outcomes"]["fidelity_deferred_mean"]) for r in rows]
        result.append({"mode": mode, "sim_time_s": horizon, "engine": engine, "threads": threads,
                       "partition": partition, "calendar": calendar, "n": len(rows),
                       "snapshot_mapping_version": mapping,
                       "wall_s_median": statistics.median(r["wall_s"] for r in rows),
                       "wall_s_mean": statistics.mean(r["wall_s"] for r in rows),
                       "wall_s_min": min(r["wall_s"] for r in rows), "wall_s_max": max(r["wall_s"] for r in rows),
                       "events": sorted(set(r["events"] for r in rows)),
                       "delivered_pairs": sorted(set(pair_counts)), "finalized_pairs": sorted(set(finalized)),
                       "fidelity": sorted(set(f for f in fidelity if f is not None))})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    rows = summarize(args.files)
    if args.json:
        print(json.dumps(rows, indent=2))
        return
    print("| Mode | Horizon (s) | Engine | MPI / threads | Partition / calendar | n | Median wall (s) | Events | Delivered pairs | NoSig finalized pairs |")
    print("|---|---:|---|---:|---|---:|---:|---|---|---|")
    for row in rows:
        values = [row["mode"], str(row["sim_time_s"]), row["engine"], str(row["threads"]),
                  row["partition"]+" / "+row["calendar"]+(f" / v{row['snapshot_mapping_version']}" if row['snapshot_mapping_version'] else ''),
                  str(row["n"]), f"{row['wall_s_median']:.6f}",
                  ", ".join(map(str,row["events"])), ", ".join(map(str,row["delivered_pairs"])),
                  ", ".join(map(str,row["finalized_pairs"])) or "—"]
        print("| "+" | ".join(values)+" |")


if __name__ == "__main__":
    main()
