#!/usr/bin/env python3
from __future__ import annotations

import argparse
import math
import sys
from collections import defaultdict
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.lines import Line2D

from _common import (EXPECTED_REPS, DataHygieneError, OKABE_ITO, STORE_STYLE,
                     annotate_output, extra, load_runs, no_data, output_dir,
                     set_log_axes, setup_style, speedup_point,
                     timing_metadata_note)


def _scenario(config_name: str) -> str | None:
    if config_name.startswith("S_"):
        return "C144"
    if config_name.startswith("M_"):
        return "C528"
    if config_name.startswith("L_"):
        return "C1584"
    return None


def _row_int(row: dict, field: str, value, minimum: int = 0) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise DataHygieneError(
            f"malformed E3/E4 row at {row.get('_source', '<row>')}: {field}={value!r}") from exc
    if parsed < minimum:
        raise DataHygieneError(
            f"malformed E3/E4 row at {row.get('_source', '<row>')}: "
            f"{field}={parsed} must be >= {minimum}")
    return parsed


def _row_wall(row: dict, field: str = "wall_s") -> float:
    try:
        value = float(row[field])
    except (KeyError, TypeError, ValueError) as exc:
        raise DataHygieneError(
            f"malformed E4 row at {row.get('_source', '<row>')}: "
            f"{field}={row.get(field)!r}") from exc
    if not math.isfinite(value) or value <= 0:
        raise DataHygieneError(
            f"malformed E4 row at {row.get('_source', '<row>')}: "
            f"{field}={value!r} must be finite and positive")
    return value


def strong_samples(rows: list[dict]) -> tuple[dict, list[str]]:
    """Build figure samples through the same cohort-safe speedup helper as macros."""
    groups = sorted({(str(row.get("config_name", "")), str(row.get("mode", "")),
                      str(row.get("store", "")), _row_int(row, "threads", row.get("threads"), 1))
                     for row in rows if row.get("engine") == "parallel"
                     and row.get("sched") == "dynamic"})
    grouped = defaultdict(list)
    issues = []
    for config_name, mode, store, workers in groups:
        scenario = _scenario(config_name)
        point = speedup_point(rows, experiment="E3", config_name=config_name,
                              mode=mode, store=store, sched="dynamic", threads=workers)
        if point.get("partial"):
            issues.append(f"E3 {config_name}/{mode}/{store}/T={workers}: "
                          f"{len(point.get('samples', {}))}/{len(EXPECTED_REPS)} speedup repetitions; "
                          f"{point.get('reason') or 'incomplete Serial or parallel repetitions'}")
        candidates = [row for row in rows if row.get("engine") == "parallel"
                      and row.get("config_name") == config_name and row.get("mode") == mode
                      and row.get("store") == store and row.get("sched") == "dynamic"
                      and _row_int(row, "threads", row.get("threads"), 1) == workers]
        manager_values = set()
        missing_manager = []
        for row in candidates:
            raw = extra(row).get("manager_threads")
            if raw is None:
                missing_manager.append(str(row.get("_source", "<row>")))
                continue
            manager_values.add(_row_int(row, "manager_threads", raw, 0))
        if missing_manager:
            issues.append(f"E3 {config_name}/{mode}/{store}/T={workers}: missing manager_threads at "
                          + ", ".join(missing_manager))
            continue
        if len(manager_values) != 1:
            issues.append(f"E3 {config_name}/{mode}/{store}/T={workers}: "
                          "manager_threads is inconsistent or unavailable")
            continue
        if scenario is None:
            issues.append(f"E3 {config_name}: unrecognized scenario name")
            continue
        total_cores = workers + next(iter(manager_values))
        key = (scenario, mode, store, total_cores)
        for rep, speedup in point.get("samples", {}).items():
            grouped[key].append({"rep": rep, "speedup": speedup,
                                 "estimate": point["serial_mean"] / point["parallel_mean"],
                                 "serial_partial": point.get("partial", False)})
        if not point.get("samples"):
            issues.append(f"E3 {config_name}/{mode}/{store}/T={workers}: no valid speedup sample "
                          f"({point.get('reason', 'no matching cohort')})")
    return grouped, issues


def weak_efficiency(rows: list[dict]) -> tuple[dict, list[str]]:
    w1_groups = defaultdict(list)
    for row in rows:
        if (row.get("engine") != "parallel" or row.get("store") != "orderfree"
                or row.get("sched") != "dynamic"):
            continue
        name = str(row.get("config_name", ""))
        if not name.startswith("W"):
            continue
        source = row.get("_source", "<row>")
        if "_" not in name:
            raise DataHygieneError(f"malformed E4 config_name at {source}: {name!r}")
        try:
            threads = int(name[1:name.index("_")])
        except (ValueError, IndexError) as exc:
            raise DataHygieneError(f"malformed E4 config_name at {source}: {name!r}") from exc
        if threads < 1:
            raise DataHygieneError(f"malformed E4 config_name at {source}: {name!r}")
        actual_threads = _row_int(row, "threads", row.get("threads"), 1)
        if actual_threads != threads:
            raise DataHygieneError(
                f"E4 {name} requires {threads} threads but row at {source} has {actual_threads}")
        _row_wall(row)
        key = _weak_pair_key(row)
        if threads == 1:
            w1_groups[key].append(row)
    w1 = {}
    for key, group in w1_groups.items():
        if len(group) != 1:
            source = group[-1].get("_source", "<row>")
            raise DataHygieneError(f"duplicate selected E4 W1 point at {source}: {key}")
        w1[key] = group[0]

    grouped = defaultdict(list)
    issues = []
    for row in rows:
        if (row.get("engine") != "parallel" or row.get("store") != "orderfree"
                or row.get("sched") != "dynamic"):
            continue
        name = str(row.get("config_name", ""))
        if not name.startswith("W"):
            continue
        source = row.get("_source", "<row>")
        if "_" not in name:
            raise DataHygieneError(f"malformed E4 config_name at {source}: {name!r}")
        try:
            threads = int(name[1:name.index("_")])
        except (ValueError, IndexError) as exc:
            raise DataHygieneError(f"malformed E4 config_name at {source}: {name!r}") from exc
        if threads < 1:
            raise DataHygieneError(f"malformed E4 config_name at {source}: {name!r}")
        wall = _row_wall(row)
        key = _weak_pair_key(row)
        base = w1.get(key)
        if base is None:
            issues.append(f"E4 {name}/{row.get('mode')}/rep={key[-2]}: no matching W1 run")
            continue
        base_wall = _row_wall(base)
        # Each sample is wall(W1, 1 thread) / wall(W_T, T threads), paired by
        # seed and repetition; the plotted point is the arithmetic mean of 5 reps.
        grouped[(str(row.get("mode")), threads)].append(
            (key[-2], base_wall / wall))
    for (mode, threads), samples in grouped.items():
        reps = [rep for rep, _ in samples]
        if set(reps) != EXPECTED_REPS or len(reps) != len(set(reps)):
            issues.append(f"E4 mode={mode}/T={threads}: {len(set(reps))}/"
                          f"{len(EXPECTED_REPS)} weak-efficiency repetitions")
    return grouped, issues


def _weak_pair_key(row: dict) -> tuple:
    source = row.get("_source", "<row>")
    required = ("hostname", "git_hash", "compiler_flags", "sim_time_s",
                "mode", "seed", "obs")
    missing = [field for field in required if row.get(field) in (None, "")]
    if missing:
        raise DataHygieneError(
            f"malformed E4 row at {source}: missing {', '.join(missing)}")
    try:
        sim_time = float(row["sim_time_s"])
        seed = int(row["seed"])
        rep = int(extra(row)["rep"])
    except (KeyError, TypeError, ValueError) as exc:
        raise DataHygieneError(f"malformed E4 pairing identity at {source}") from exc
    if not math.isfinite(sim_time) or sim_time <= 0 or seed < 1 or rep < 1:
        raise DataHygieneError(f"malformed E4 pairing identity at {source}")
    return (row["hostname"], row["git_hash"], row["compiler_flags"], sim_time,
            row["mode"], seed, rep, row["obs"])


def c1584_timing_note(rows: list[dict], experiments_spec: Path | None = None) -> str:
    """Describe the C1584 horizon and repetition count from the run plan/data."""
    return timing_metadata_note(rows, "E3", experiments_spec)


def _summarize(samples: list[dict]) -> tuple[float, float, float, bool] | None:
    if not samples:
        return None
    reps = [item["rep"] for item in samples]
    values = [item["speedup"] for item in samples]
    return (samples[0]["estimate"], min(values), max(values),
            set(reps) != EXPECTED_REPS or len(reps) != len(set(reps))
            or any(item.get("serial_partial", False) for item in samples))


def _weak_mean(samples: list[tuple[int, float]]) -> float:
    return float(np.mean([value for _rep, value in samples]))


def _padded_log_limits(values: list[float]) -> tuple[float, float] | None:
    """Return log-axis limits that leave multiplicative room around all data."""
    if not values:
        return None
    if any(not math.isfinite(value) or value <= 0 for value in values):
        raise DataHygieneError("logarithmic speedup axis values must be finite and positive")
    margin = 1.12
    return min(values) / margin, max(values) * margin


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--out", type=Path, default=Path("paper_figs"))
    args = parser.parse_args()
    setup_style()
    output_dir(args.out)
    rows = load_runs(args.results, {"E3", "E4"})
    e3 = [row for row in rows if row.get("_experiment") == "E3"]
    e4 = [row for row in rows if row.get("_experiment") == "E4"]
    strong, strong_issues = strong_samples(e3)
    weak, weak_issues = weak_efficiency(e4)

    fig, axes = plt.subplots(2, 2, figsize=(7.0, 4.25))
    axes = axes.ravel()
    for ax, scenario in zip(axes[:3], ("C144", "C528", "C1584")):
        has_data = False
        ideal_points = set()
        axis_values = []
        for store in ("orderfree", "central", "sharded", "globallock"):
            color, marker, label = STORE_STYLE[store]
            for mode, linestyle in (("direct", "-"), ("memory", "--")):
                points = sorted((total, values) for (sc, md, st, total), values in strong.items()
                                if sc == scenario and md == mode and st == store)
                if not points:
                    continue
                has_data = True
                xs, means = [], []
                for total_cores, samples in points:
                    summary = _summarize(samples)
                    if summary is None:
                        continue
                    mean_value, minimum, maximum, partial = summary
                    xs.append(total_cores)
                    means.append(mean_value)
                    axis_values.extend((minimum, maximum))
                    ideal_points.add(total_cores)
                    ax.errorbar([total_cores], [mean_value],
                                yerr=[[mean_value - minimum], [maximum - mean_value]],
                                color=color, linewidth=0.7, capsize=1.5)
                    ax.scatter([total_cores], [mean_value],
                               facecolors="white" if partial else color,
                               edgecolors=color, marker=marker, s=22, zorder=4)
                    if partial:
                        ax.annotate(f"{len(samples)}/5", (total_cores, mean_value),
                                    xytext=(2, 3), textcoords="offset points", fontsize=8)
                if xs:
                    ax.plot(xs, means, color=color, linestyle=linestyle,
                            linewidth=1.05, label=f"{label}, {mode}")
        if ideal_points:
            ideal_x = sorted(ideal_points)
            axis_values.extend(ideal_x)
            ax.plot(ideal_x, ideal_x, color="#555555", linestyle=":", linewidth=0.9,
                    label="Ideal" if scenario == "C144" else None)
            set_log_axes(ax)
            ax.axhline(1, color="#999999", linestyle=":", linewidth=0.65)
            ax.set_xlim(left=1)
            ax.set_xticks([1, 2, 4, 8, 16])
            ax.set_ylim(*_padded_log_limits(axis_values))
        else:
            no_data(ax)
        ax.text(0.04, 0.94, scenario, transform=ax.transAxes, va="top", fontweight="bold")
        ax.set_xlabel("Total cores used (workers + managers)")
        ax.set_ylabel("Speedup vs. Serial")

    ax = axes[3]
    if weak:
        for mode, style, color in (("direct", "-", OKABE_ITO["blue"]),
                                   ("memory", "--", OKABE_ITO["green"])):
            points = sorted((threads, values) for (md, threads), values in weak.items()
                            if md == mode)
            if points:
                xs, ys = [], []
                for thread_count, samples in points:
                    reps = [rep for rep, _ in samples]
                    partial = len(set(reps)) != 5 or len(reps) != len(set(reps))
                    xs.append(thread_count)
                    ys.append(_weak_mean(samples))
                    ratios = [ratio for _rep, ratio in samples]
                    ax.vlines(thread_count, min(ratios), max(ratios), color=color, linewidth=0.9)
                    ax.scatter([thread_count], [ys[-1]],
                               facecolors="white" if partial else color,
                               edgecolors=color, marker="o", s=22, zorder=4)
                    if partial:
                        ax.annotate(f"{len(samples)}/5", (thread_count, ys[-1]),
                                    xytext=(2, 3), textcoords="offset points", fontsize=8)
                ax.plot(xs, ys, color=color, linestyle=style, linewidth=1.1, label=mode)
        ax.axhline(1.0, color="#555555", linestyle=":", linewidth=0.9)
        ax.set_xticks(sorted({t for _mode, t in weak}))
        ax.set_xlabel("Threads")
        ax.set_ylabel("Event-rate weak-scaling efficiency")
        ax.text(0.96, 0.94, "Fixed C528 topology", transform=ax.transAxes, ha="right", va="top")
        ax.set_ylim(bottom=0)
    else:
        no_data(ax)
        ax.set_xlabel("Threads")
        ax.set_ylabel("Event-rate weak-scaling efficiency")
        ax.text(0.96, 0.94, "Fixed C528 topology", transform=ax.transAxes, ha="right", va="top")

    store_handles = [Line2D([0], [0], color=STORE_STYLE[s][0], marker=STORE_STYLE[s][1],
                            linewidth=1, markersize=4, label=STORE_STYLE[s][2])
                     for s in ("orderfree", "central", "sharded", "globallock")]
    mode_handles = [Line2D([0], [0], color=OKABE_ITO["black"], linestyle=style,
                           linewidth=1, label=mode)
                    for mode, style in (("direct", "-"), ("memory", "--"))]
    fig.legend(handles=store_handles, loc="lower center", ncol=4,
               bbox_to_anchor=(0.5, 0.105), frameon=False)
    fig.legend(handles=mode_handles, loc="lower center", ncol=2,
               bbox_to_anchor=(0.5, 0.065), frameon=False)
    annotate_output(fig, args.results, ("E3", "E4"),
                    extra_partial=strong_issues or weak_issues)
    fig.tight_layout(rect=(0, 0.18, 1, 1), pad=0.75)
    fig.savefig(args.out / "fig_e3_e4_scale.pdf")
    plt.close(fig)
    if not e3:
        print("warning: no selected E3 result lines; strong scaling is PARTIAL", file=sys.stderr)
    if not e4:
        print("warning: no selected E4 result lines; weak scaling is PARTIAL", file=sys.stderr)


if __name__ == "__main__":
    main()
