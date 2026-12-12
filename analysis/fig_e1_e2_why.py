#!/usr/bin/env python3
from __future__ import annotations

import argparse
import math
import sys
from collections import defaultdict
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

from _common import (OKABE_ITO, load_csv,
                     annotate_output, no_data, output_dir,
                     selected_trace_summary, setup_style)


def e1_per_rep(rows: list[dict], expected_windows: int | None = None) -> dict[int, tuple[float, float]]:
    windows: dict[int, dict[int, dict]] = defaultdict(dict)
    invalid_reps = set()
    for row in rows:
        try:
            rep, window = int(row["rep"]), int(row["window"])
            if window in windows[rep]:
                print(f"warning: duplicate E1 window row rep={rep} window={window}; "
                      "excluding repetition", file=sys.stderr)
                invalid_reps.add(rep)
            else:
                windows[rep][window] = row
        except (KeyError, TypeError, ValueError):
            continue
    complete = {
        rep: {window: row for window, row in values.items()
              if str(row.get("partial", "0")) != "1"}
        for rep, values in windows.items()
    }
    expected_windows = (expected_windows if expected_windows is not None else
                        max((len(values) for values in complete.values()), default=0))
    result = {}
    for rep, values in complete.items():
        indexes = sorted(values)
        if (rep in invalid_reps or len(indexes) != expected_windows
                or indexes != list(range(expected_windows))):
            print(f"warning: incomplete E1 windows for rep={rep}: "
                  f"have {len(indexes)}/{expected_windows}; excluding repetition",
                  file=sys.stderr)
            continue
        ordered = [values[index] for index in indexes]
        total = sum(int(r["window_events"]) for r in ordered)
        if total <= 0:
            continue
        weighted_bound = 0.0
        merged_events = 0
        for row in ordered:
            count = int(row["window_events"])
            comp = int(row["largest_component_events"])
            if count > 0 and comp > 0:
                weighted_bound += count * count / comp
                merged_events += comp
        result[rep] = (weighted_bound / total, merged_events / total)
    return result


def _summary_window_count(data: dict | None, label: str) -> int | None:
    if data is None:
        print(f"warning: missing selected trace summary {label}", file=sys.stderr)
        return None
    if data.get("trace_complete") is False:
        details = "; ".join(data.get("trace_warnings", [])) or "trace integrity check failed"
        print(f"warning: incomplete trace summary {label}: {details}", file=sys.stderr)
    elif data.get("trace_complete") is not True:
        print(f"warning: {label} has no trace completeness flag", file=sys.stderr)
    try:
        return int(data["expected_bins_or_windows"])
    except (KeyError, TypeError, ValueError):
        return None


def _warn_incomplete_summary(data: dict | None, label: str) -> None:
    if data is None:
        print(f"warning: {label} selected trace summary is missing or invalid", file=sys.stderr)
        return
    if data.get("trace_complete") is False:
        details = "; ".join(data.get("trace_warnings", [])) or "trace integrity check failed"
        print(f"warning: {label} trace is incomplete: {details}", file=sys.stderr)
    elif data.get("trace_complete") is not True:
        print(f"warning: {label} summary has no trace completeness flag", file=sys.stderr)


def e2_imbalance(rows: list[dict]) -> dict[tuple[int, int, str], float]:
    assignments = {"geo": "thread_geo", "SA": "thread_sa", "oracle": "thread_oracle"}
    loads: dict[tuple[int, int, str, int], float] = defaultdict(float)
    for row in rows:
        try:
            rep = int(row["rep"])
            threads = int(row["thread_count"])
            lp_events = float(row["events"])
            for placement, field in assignments.items():
                loads[(rep, threads, placement, int(row[field]))] += lp_events
        except (KeyError, ValueError):
            continue
    result = {}
    groups = {(rep, threads, placement)
              for rep, threads, placement, _thread in loads}
    for rep, threads, placement in groups:
        # Empty threads are part of the placement and contribute zero to the mean.
        values = [loads.get((rep, threads, placement, thread), 0.0)
                  for thread in range(threads)]
        total = sum(values)
        if values and total > 0:
            result[(rep, threads, placement)] = max(values) / (total / threads)
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--out", type=Path, default=Path("paper_figs"))
    args = parser.parse_args()
    setup_style()
    out = output_dir(args.out)

    fig, (ax_bound, ax_imbalance) = plt.subplots(1, 2, figsize=(7.0, 2.4),
                                             gridspec_kw={"width_ratios": [1, 1]})
    scenarios = ("C144", "C528", "C1584")
    modes = ("direct", "memory")
    values = []
    bound_rows: dict[tuple[str, str], list[dict]] = {}
    trace_partial = False
    for scenario in scenarios:
        for mode in modes:
            stem = f"E1_{scenario}_{mode}_summary.json"
            summary, manifest = selected_trace_summary(args.results, "E1", stem)
            path = args.results / "analysis" / f"E1_{scenario}_{mode}.csv"
            rows = load_csv(path) if manifest is not None else []
            bound_rows[(scenario, mode)] = rows
            if summary is None or manifest is None or not rows:
                trace_partial = True
            elif summary.get("trace_complete") is not True:
                trace_partial = True
            expected_windows = _summary_window_count(summary, stem)
            if expected_windows is not None:
                partial_count = int(any(str(row.get("partial", "0")) == "1" for row in rows))
                expected_windows = max(0, expected_windows - partial_count)
            rep_values = e1_per_rep(rows, expected_windows)
            if rep_values:
                values.append(float(np.median([v[0] for v in rep_values.values()])))
            else:
                trace_partial = True
                values.append(float("nan"))
    if any(math.isfinite(v) for v in values):
        xs = np.arange(len(scenarios))
        for idx, mode in enumerate(modes):
            ax_bound.bar(xs + (idx - .5) * .36, values[idx::2], width=.35,
                         color=(OKABE_ITO["blue"], OKABE_ITO["green"])[idx], hatch=("", "///")[idx], label=mode,
                         edgecolor="#333333", linewidth=.5)
        ax_bound.set_xticks(xs, scenarios)
        ax_bound.set_ylabel("Event-count parallelism (×)")
        ax_bound.set_ylim(0, max(v for v in values if math.isfinite(v)) * 1.28)
        ax_bound.legend(loc="upper center", ncol=2)
    else:
        no_data(ax_bound)
        ax_bound.set_ylabel("Event-count parallelism (×)")
    ax_bound.text(-0.13, 1.03, "(a)", transform=ax_bound.transAxes, fontweight="bold")

    e2_summary, manifest = selected_trace_summary(args.results, "E2", "E2_M_long_summary.json")
    _warn_incomplete_summary(e2_summary, "E2")
    rows = load_csv(args.results / "analysis" / "E2_imbalance.csv") if manifest else []
    trace_partial |= not e2_summary or e2_summary.get("trace_complete") is not True
    placements = (("static-geo", "Geographic"), ("static-sa", "Annealed"),
                  ("static-oracle", "Pilot LPT"))
    for index, (key, _) in enumerate(placements):
        series = [float(row["max_mean"]) for row in rows
                  if row["placement"] == key and int(row["thread_count"]) == 16
                  and int(row["events"]) > 0]
        if not series:
            trace_partial = True
            continue
        low, mid, high = np.percentile(series, [10, 50, 90])
        ax_imbalance.errorbar(index, mid, yerr=[[mid-low], [high-mid]], fmt="o",
                         color=OKABE_ITO["blue"], capsize=5)
        ax_imbalance.annotate(f"{mid:.2f}", (index, high), xytext=(0, 4),
                         textcoords="offset points", ha="center")
    ax_imbalance.set_xticks(range(3), [name for _, name in placements])
    ax_imbalance.set_xlim(-.45, 2.45)
    ax_imbalance.margins(y=.25)
    ax_imbalance.axhline(1, linestyle=":", color="#555555")
    ax_imbalance.set_ylabel("Heaviest / mean worker load")
    ax_imbalance.text(-0.08, 1.03, "(b)", transform=ax_imbalance.transAxes, fontweight="bold")
    annotate_output(fig, args.results, ("E1", "E2"), extra_partial=trace_partial)
    fig.tight_layout(pad=0.8)
    fig.savefig(out / "fig_e1_e2_why.pdf")
    plt.close(fig)

    if not any(bound_rows.values()):
        print("warning: no E1 trace summaries found; panel (a) has no data", file=sys.stderr)
if __name__ == "__main__":
    main()
