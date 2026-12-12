#!/usr/bin/env python3
"""Print two-run means and fractions of available worker seconds from simulator JSONL.

Separate tables prevent mixing configurations, seeds, builds or variants. Efficiency
is parallel-1 wall / (workers * wall); phases are sums / (workers * wall).
"""
import argparse
from collections import defaultdict
import json
from statistics import mean


def tables(rows):
    groups = defaultdict(list)
    for row in rows:
        key = (row["config_hash"], row.get("seed"), row.get("hostname"),
               row.get("compiler_flags"), row.get("git_hash"), row.get("git_dirty"),
               row.get("extra", {}).get("instrumented"), row.get("compiler"),
               row.get("build_type"), row.get("tsan"))
        groups[key].append(row)
    for key, runs in groups.items():
        serial = [r["wall_s"] for r in runs if r["engine"] == "serial"]
        variants = defaultdict(lambda: defaultdict(list))
        for row in runs:
            if row["engine"] == "parallel":
                variants[(row.get("store"), row.get("sched"), row.get("obs"), row.get("pinned"),
                          row.get("extra", {}).get("instrumented"))][row["threads"]].append(row)
        for variant, by_thread in sorted(variants.items()):
            print(f"config={runs[0].get('config_name', key[0])} hash={key[0]} seed={key[1]} variant={variant}")
            print("threads runs wall_s speedup efficiency event lock barrier drain observe sched rounds events/round active_lps max/mean_load event+lock_s moves/reassign steals/round nonowner_fraction")
            serial_mean = mean(serial) if serial else None
            p1 = mean(r["wall_s"] for r in by_thread[1]) if 1 in by_thread else None
            for threads, points in sorted(by_thread.items()):
                wall = mean(r["wall_s"] for r in points)
                phases = [mean(r["phase_s"].get(p, 0) for r in points) / (threads * wall)
                          for p in ("event", "lock", "barrier", "drain", "observe", "sched")]
                rounds = mean(r["windows"] for r in points)
                stats = [r.get("extra", {}).get("round_stats", {}) for r in points]
                active = mean(s["active_lps_mean"] for s in stats) if all("active_lps_mean" in s for s in stats) else None
                imbalance = mean(s["max_mean_worker_events"] for s in stats) if all("max_mean_worker_events" in s for s in stats) else None
                values = [threads, len(points), f"{wall:.6f}",
                          f"{serial_mean / wall:.3f}" if serial_mean else "NA",
                          f"{p1 / (threads * wall):.3%}" if p1 else "NA"]
                values += [f"{x:.3%}" for x in phases]
                values += [f"{rounds:.0f}", f"{mean(r['events'] for r in points) / rounds:.1f}" if rounds else "0",
                           f"{active:.1f}" if active is not None else "NA",
                           f"{imbalance:.3f}" if imbalance is not None else "NA"]
                values += [f"{mean(r['phase_s'].get('event', 0) + r['phase_s'].get('lock', 0) for r in points):.6f}"]
                for field in ("moved_lps_mean", "stolen_lps_mean", "non_owner_event_fraction"):
                    extras = [r.get("extra", {}) for r in points]
                    value = mean(e[field] for e in extras) if all(field in e for e in extras) else None
                    values.append(f"{value:.6f}" if value is not None else "NA")
                print(" ".join(map(str, values)))
            print()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result")
    args = parser.parse_args()
    with open(args.result) as source:
        tables([json.loads(line) for line in source if line.strip()])
