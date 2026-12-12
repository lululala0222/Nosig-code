"""Export the selected timing, worker-phase and event-rate audit data."""
import argparse
from collections import defaultdict
import csv
from pathlib import Path
from statistics import mean, stdev

from _common import EXPECTED_REPS, counts_match, load_runs
from fig_e3_e4_scale import weak_efficiency


def write_csv(path, rows):
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--out", type=Path, default=Path("paper_figs"),
                        help="output directory already populated by build_all.py")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    rows = load_runs(args.results, {"E3", "E4", "E5", "E7"})
    workloads = defaultdict(list)
    for row in rows:
        workloads[(row["_experiment"], row["config_name"])].append(row)
    identity_fields = ("hostname", "git_hash", "compiler", "compiler_flags", "config_hash",
                       "sim_time_s", "seed", "obs", "lookahead_ns", "events")
    for key, cohort in workloads.items():
        reference = cohort[0]
        for row in cohort:
            if (any(row[field] != reference[field] for field in identity_fields)
                    or not counts_match(row, reference)):
                raise ValueError(f"workload mismatch in {key} at {row['_source']}")
            if row["engine"] == "parallel":
                info = row["extra"]
                cpus = info["cpus"] + info["manager_cpus"]
                cores = row["threads"] + info["manager_threads"]
                if not row["pinned"] or len(cpus) != cores or len(set(cpus)) != cores:
                    raise ValueError(f"affinity mismatch at {row['_source']}")

    with (args.out / "timing_cohorts.csv").open(newline="") as handle:
        grouped = defaultdict(list)
        for row in csv.DictReader(handle):
            key = tuple(row[field] for field in
                        ("sweep", "config_name", "engine", "store", "sched", "cores"))
            grouped[key].append(row)
    points = []
    for key, samples in sorted(grouped.items()):
        samples.sort(key=lambda row: int(row["rep"]))
        if [int(row["rep"]) for row in samples] != sorted(EXPECTED_REPS):
            raise ValueError(f"missing or duplicate repetitions at {key}")
        first = samples[0]
        walls = [float(row["wall_s"]) for row in samples]
        ratios = [float(row["speedup"]) for row in samples if row["speedup"]]
        points.append(dict(zip(("sweep", "config", "engine", "store", "sched", "cores"), key),
                           reps=len(samples), events=first["events"],
                           source_rate_hz=first["source_rate_hz"],
                           events_per_nominal_window=first["events_per_nominal_window"],
                           mean_wall_s=mean(walls),
                           sd_wall_s=stdev(walls) if len(walls) > 1 else "",
                           wall_s_by_rep=walls, serial_mean_s=first["serial_mean_s"],
                           speedup=first["point_speedup"], efficiency=first["efficiency"],
                           speedup_min=min(ratios, default=""),
                           speedup_max=max(ratios, default="")))
    write_csv(args.out / "audit_timing_points.csv", points)

    weak_rows = [row for row in rows if row["_experiment"] == "E4"]
    paired, issues = weak_efficiency(weak_rows)
    if issues:
        raise ValueError(issues)
    weak, phases = [], []
    for row in rows:
        if row["engine"] != "parallel":
            continue
        info = row["extra"]
        rep = info["rep"]
        identity = dict(sweep=row["_experiment"], source=row["_source"],
                        config=row["config_name"], mode=row["mode"],
                        store=row["store"], sched=row["sched"], workers=row["threads"],
                        managers=info["manager_threads"], rep=rep, wall_s=row["wall_s"])
        if row["_experiment"] == "E4":
            ratios = dict(paired[(row["mode"], row["threads"])])
            counts = row["metrics"]["counts"]["events_by_type"]
            weak.append(dict(identity, source_rate_hz=info["source_rate_hz"],
                             events=row["events"], **counts, windows=row["windows"],
                             **info["round_stats"], paired_efficiency=ratios[rep],
                             efficiency_mean=mean(ratios.values()),
                             efficiency_min=min(ratios.values()),
                             efficiency_max=max(ratios.values())))
        elif (row["_experiment"] == "E5" or
              (row["config_name"] == "L_memory" and
               row["threads"] + info["manager_threads"] == info["physical_cores"])):
            total = sum(row["phase_s"].values())
            for phase, seconds in row["phase_s"].items():
                workers = info["worker_phase_s"][phase]
                phases.append(dict(identity, phase=phase, total_worker_s=seconds,
                                   mean_worker_s=mean(workers), max_worker_s=max(workers),
                                   worker_share=seconds / total))
    write_csv(args.out / "audit_e4.csv", weak)
    write_csv(args.out / "audit_worker_phases.csv", phases)


if __name__ == "__main__":
    main()
