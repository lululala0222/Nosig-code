#!/usr/bin/env python3
"""Render only completed, policy-matched memory timing points."""
import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import mean, stdev

REPETITIONS = range(1, 6)
SCENARIOS = {
    "S_memory": ("C144", 10),
    "M_memory": ("C528", 60),
    "L_memory": ("C1584", 15),
}


def matched_points(path):
    groups = defaultdict(list)
    build = None
    for lineno, line in enumerate(path.read_text().splitlines(), 1):
        row = json.loads(line)
        info = row["extra"]
        engine = row["engine"]
        n = 1 if engine == "serial" else 16
        context = f"{path}:{lineno}"
        if (engine not in {"serial", "parallel"} or row["config_name"] not in SCENARIOS
                or row["hostname"] != "gpu4" or row["mode"] != "memory"
                or row["obs"] != "deferred" or row["seed"] != 1 or row["threads"] != n
                or row["build_type"] != "Release" or row["git_dirty"] or row["tsan"]
                or row["sim_time_s"] != SCENARIOS[row["config_name"]][1]
                or row["store"] != ("serial" if n == 1 else "orderfree")
                or len(set(info["affinity_cpus"])) != n or info.get("manager_threads", 0) != 0
                or info["experiment"] != "E3M_MATCHED"
                or info["delivery_time_reads"] != 0
                or row["metrics"]["outcomes"]["fidelity_naive_n"] is not None
                or row["metrics"]["outcomes"]["fidelity_naive_mean"] is not None
                or "naive_reads" in row["metrics"]["counts"]
                or not (math.isfinite(row["wall_s"]) and row["wall_s"] > 0)):
            raise ValueError(f"invalid matched observation, workload or timing at {context}")
        if n != 1 and (row["sched"] != "dynamic" or not row["pinned"]
                       or info["cpus"] != info["affinity_cpus"]):
            raise ValueError(f"worker affinity or scheduler mismatch at {context}")
        if info["execution_order"] != lineno:
            raise ValueError(f"nonconsecutive execution order at {context}")
        identity = row["git_hash"], row["compiler"], row["compiler_flags"], info["binary_sha256"]
        if build is None:
            build = identity
        if build != identity:
            raise ValueError(f"campaign build mismatch at {context}")
        groups[row["config_name"]].append(row)

    if set(groups) != SCENARIOS.keys():
        raise ValueError("matched campaign is missing one or more scenario cohorts")
    points = []
    for name, (scenario, horizon) in SCENARIOS.items():
        rows = groups[name]
        first = rows[0]
        first_extra = first["extra"]
        fields = ("git_hash", "compiler", "compiler_flags", "config_hash", "lookahead_ns", "events")
        for row in rows:
            info = row["extra"]
            if (any(row[k] != first[k] for k in fields)
                    or row["metrics"]["counts"] != first["metrics"]["counts"]
                    or any(info[k] != first_extra[k] for k in ("binary_sha256", "config_source_sha256"))
                    or info["affinity_cpus"][0] != first_extra["affinity_cpus"][0]):
                raise ValueError(f"build, protocol counts, or CPU 0 differs within {scenario}")
        walls = {}
        for engine in ("serial", "parallel"):
            samples = sorted((r["extra"]["rep"], r["wall_s"]) for r in rows if r["engine"] == engine)
            if [rep for rep, _ in samples] != list(REPETITIONS):
                raise ValueError(f"incomplete or duplicate {scenario}/{engine} repetitions")
            walls[engine] = [wall for _, wall in samples]
        serial, parallel = walls["serial"], walls["parallel"]
        baseline = mean(serial)
        speedup = baseline / mean(parallel)
        points.append(dict(scenario=scenario, horizon_s=horizon, events=first["events"], cores=16,
                           serial_wall_s_by_rep=serial, parallel_wall_s_by_rep=parallel,
                           serial_mean_s=baseline, parallel_mean_s=mean(parallel),
                           serial_sd_s=stdev(serial), parallel_sd_s=stdev(parallel),
                           speedup=speedup, efficiency=speedup / 16,
                           observed_min=baseline / max(parallel), observed_max=baseline / min(parallel)))
    return points


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=Path("results/raw/e3m_matched/gpu4.jsonl"))
    parser.add_argument("--out", type=Path, default=Path("paper_figs"))
    args = parser.parse_args()
    points = matched_points(args.raw)
    args.out.mkdir(exist_ok=True, parents=True)
    with (args.out / "matched_memory.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=points[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(points)
    def mean_sd(avg, sd):
        # Three decimals for small wall times or sub-0.1 s SDs; two otherwise.
        digits = 3 if sd < 0.1 else 2
        return (
            f"{avg:.{digits}f}" + r" $\pm$ " + f"{sd:.{digits}f}")
    lines = [r"\begin{tabular}{@{}lrrrrr@{}}", r"\toprule",
             r"Scenario & Horizon (s) & Events (M) & Serial (s) & NoSig (s) & Speedup \\", r"\midrule"]
    for p in points:
        serial = mean_sd(p['serial_mean_s'], p['serial_sd_s'])
        parallel = mean_sd(p['parallel_mean_s'], p['parallel_sd_s'])
        lines.append(f"{p['scenario']} & {p['horizon_s']} & {p['events']/1e6:.2f} & {serial} & {parallel}"
                     f" & {p['speedup']:.2f}" + r" \\")
    lines += [r"\bottomrule", r"\end{tabular}", ""]
    (args.out / "tab_matched_memory.tex").write_text("\n".join(lines))
    tags = ("Small", "Medium", "Large")
    macros = ["% Generated by tab_matched_memory.py from the complete matched campaign."]
    for tag, point in zip(tags, points):
        macros.append(rf"\newcommand{{\matchedMemorySpeedup{tag}}}{{{point['speedup']:.1f}}}")
    (args.out / "numbers_matched_memory.tex").write_text("\n".join(macros) + "\n")


if __name__ == "__main__":
    main()
