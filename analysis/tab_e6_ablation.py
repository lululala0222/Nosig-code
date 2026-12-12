#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from _common import (EXPECTED_REPS, DataHygieneError, extra,
                     experiment_repetitions, load_campaign, load_runs,
                     speedup_point, speedup_stats, timing_metadata_note)


SCHEDS = (
    ("static-geo", "Geo"), ("static-sa", "SA"), ("static-oracle", "Oracle"),
    ("dynamic", "Dynamic (sticky)"), ("dynamic-claim", "Dynamic-claim"),
)
STORES = (("central", "Central"), ("sharded", "Sharded"),
          ("globallock", "Global lock"), ("orderfree", "Order-free"))


def _workers_for(rows: list[dict], store: str, core_budget: int) -> int | None:
    candidates = [row for row in rows if row.get("_experiment") == "E5"
                  and row.get("config_name") == "L_direct" and row.get("mode") == "direct"
                  and row.get("engine") == "parallel" and row.get("store") == store]
    workers = set()
    for row in candidates:
        managers = extra(row).get("manager_threads")
        if managers is None:
            print(f"warning: E5 {store}: manager_threads missing at "
                  f"{row.get('_source', '<row>')}", file=sys.stderr)
            return None
        try:
            worker_count = int(row["threads"])
            manager_count = int(managers)
        except (KeyError, TypeError, ValueError) as exc:
            raise DataHygieneError(
                f"invalid E5 worker/manager count at {row.get('_source', '<row>')}") from exc
        if worker_count < 1 or manager_count < 0:
            raise DataHygieneError(
                f"invalid E5 worker/manager count at {row.get('_source', '<row>')}")
        if worker_count + manager_count == core_budget:
            workers.add(worker_count)
    return next(iter(workers)) if len(workers) == 1 else None


def _manager_note(rows: list[dict]) -> str:
    pieces = []
    for store, label in STORES:
        candidates = [row for row in rows if row.get("_experiment") == "E5"
                      and row.get("config_name") == "L_direct"
                      and row.get("engine") == "parallel" and row.get("store") == store]
        values = set()
        missing = False
        for row in candidates:
            value = extra(row).get("manager_threads")
            if value is None:
                missing = True
                continue
            try:
                parsed = int(value)
            except (TypeError, ValueError) as exc:
                raise DataHygieneError(
                    f"invalid manager_threads at {row.get('_source', '<row>')}") from exc
            if parsed < 0:
                raise DataHygieneError(
                    f"invalid manager_threads at {row.get('_source', '<row>')}")
            values.add(parsed)
        count = next(iter(values)) if len(values) == 1 and not missing else None
        pieces.append(f"{label} {count if count is not None else 'TBD'}")
    return "Manager threads from selected rows: " + ", ".join(pieces) + "."


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--out", type=Path, default=Path("paper_figs"))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    rows = load_runs(args.results, {"E3", "E5"})
    campaign = load_campaign(args.results)
    if campaign.get("physical_cores") is None:
        raise DataHygieneError("campaign selection is missing physical_cores")
    core_budget = int(campaign["physical_cores"])
    repetitions = experiment_repetitions("E5")
    lines = [f"% {campaign.get('label', 'campaign')}",
             "% Speedup is mean Serial wall time / mean parallel wall time.",
             r"\begin{tabular}{@{}lrrrrr@{}}",
             r"\toprule",
             r"Store & Geo & SA & Oracle & Sticky & Claim \\",
             r"\midrule"]
    entries = []
    best = -float("inf")
    for store, label in STORES:
        cells = []
        workers = _workers_for(rows, store, core_budget)
        for sched, _sched_label in SCHEDS:
            point = ({"samples": {}, "partial": True} if workers is None else
                     speedup_point(rows, experiment="E5", config_name="L_direct", mode="direct",
                                   store=store, sched=sched, threads=workers))
            stats = speedup_stats(point)
            reps = set(point.get("samples", {}))
            if point.get("partial") or reps != EXPECTED_REPS:
                cell = (rf"\PH{{PARTIAL {len(reps)}/{repetitions}}}" if reps else r"\PH{TBD}")
            else:
                best = max(best, stats["estimate"])
                center = f"{stats['estimate']:.2f}"
                cell = f"{center} [{stats['min']:.2f}--{stats['max']:.2f}]"
            cells.append((stats["estimate"] if not point["partial"] else None, cell))
        entries.append((label, cells))
    for label, cells in entries:
        formatted = [rf"\textbf{{{cell}}}" if score == best else cell for score, cell in cells]
        lines.append(label + " & " + " & ".join(formatted) + r" \\")
    lines += [r"\bottomrule", r"\end{tabular}",
              "% " + timing_metadata_note(rows, "E5"),
              "% " + _manager_note(rows), ""]
    (args.out / "tab_e6_ablation.tex").write_text("\n".join(lines), encoding="utf-8")

    write_timing_table(rows, core_budget, args.out)
    write_timing_cohorts(rows + load_runs(args.results, {"E7"}), args.out)


def write_timing_cohorts(rows: list[dict], out: Path) -> None:
    """One row per selected timing, with the full within-sweep baseline identity."""
    fields = ["sweep", "config_name", "config_hash", "sim_time_s", "mode", "obs", "hostname",
              "git_hash", "compiler_flags", "seed", "engine", "store", "sched", "workers",
              "managers", "cores", "rep", "events", "wall_s", "serial_mean_s", "speedup",
              "parallel_mean_s", "point_speedup", "efficiency",
              "source", "worker_cpus", "manager_cpus", "delivery_time_reads",
              "config_file", "config_source_sha256", "timestamp", "source_rate_hz",
              "events_per_nominal_window"]
    by_point = {}
    with (out / "timing_cohorts.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            record = {name: row[name] for name in fields if name in row}
            info = extra(row)
            workers = int(row["threads"])
            managers = int(info.get("manager_threads", 0))
            rep = int(info["rep"])
            record.update(sweep=row["_experiment"], workers=workers, managers=managers,
                          cores=workers + managers, rep=rep, source=row.get("_source"),
                          worker_cpus=info.get("cpus"), manager_cpus=info.get("manager_cpus"),
                          delivery_time_reads=row.get("metrics", {}).get("counts", {}).get("naive_reads"),
                          config_source_sha256=info.get("config_source_sha256"),
                          source_rate_hz=info.get("source_rate_hz"),
                          events_per_nominal_window=row.get("metrics", {}).get("derived", {}).get("events_per_window"))
            if row["engine"] == "parallel":
                key = (row["_experiment"], row["config_name"], row["mode"],
                       row["store"], row["sched"], workers)
                if key not in by_point:
                    by_point[key] = speedup_point(rows, experiment=key[0], config_name=key[1],
                                                  mode=key[2], store=key[3], sched=key[4],
                                                  threads=workers)
                point = by_point[key]
                if not point["partial"]:
                    estimate = speedup_stats(point)["estimate"]
                    record.update(serial_mean_s=point["serial_mean"], speedup=point["samples"][rep],
                                  parallel_mean_s=point["parallel_mean"], point_speedup=estimate,
                                  efficiency=estimate / (workers + managers))
            writer.writerow(record)


def write_timing_table(rows: list[dict], core_budget: int, out: Path) -> None:
    # The two sweeps have separate Serial baselines. Use the same repetition
    # identities and ratio helper as the scaling figure and the ablation.
    lines = ["% Means of the five selected raw wall times per variant.",
             r"\begin{tabular}{@{}llrrrrr@{}}", r"\toprule",
             r"Sweep & Mode & Events (M) & Serial (s) & Central (s) & NoSig (s) & Serial (M/s) \\",
             r"\midrule"]
    for experiment, mode in (("E3", "direct"), ("E3", "memory"), ("E5", "direct")):
        config = f"L_{mode}"
        group = [r for r in rows if r["_experiment"] == experiment and r["config_name"] == config]
        points = [speedup_point(group, experiment=experiment, config_name=config, mode=mode,
                                store=store, sched="dynamic", threads=workers)
                  for store, workers in (("central", core_budget-1), ("orderfree", core_budget))]
        events = {r["events"] for r in group}
        if any(pt["partial"] for pt in points) or len(events) != 1:
            cells = [r"\PH{TBD}"] * 5
        else:
            event_m = events.pop() / 1e6
            baseline = points[0]["serial_mean"]
            times = [pt["parallel_mean"] for pt in points]
            cells = [f"{v:.2f}" for v in (event_m, baseline, *times, event_m/baseline)]
        label = "Scaling" if experiment == "E3" else "Ablation"
        lines.append(" & ".join([label, mode, *cells]) + r" \\")
    lines.extend([r"\bottomrule", r"\end{tabular}", ""])
    (out / "tab_timing.tex").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
