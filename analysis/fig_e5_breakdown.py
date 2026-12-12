#!/usr/bin/env python3
from __future__ import annotations

import argparse
import math
from collections import defaultdict
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

from _common import (DataHygieneError, OKABE_ITO, PHASES, PHASE_STYLE,
                     annotate_output, extra, load_campaign, load_runs, no_data,
                     output_dir, setup_style)


STORES = ("orderfree", "central", "sharded", "globallock")
SCHEDULERS = ("static-geo", "static-sa", "static-oracle", "dynamic", "dynamic-claim")
SCHED_CODE = {"static-geo": "GEO", "static-sa": "SA", "static-oracle": "ORC",
              "dynamic": "DYN", "dynamic-claim": "CLM"}
STORE_CODE = {"orderfree": "OF", "central": "CE", "sharded": "SH",
              "globallock": "GL"}
PHASE_HATCH = {"event": "", "lock": "///", "barrier": "\\\\\\", "drain": "xx",
               "observe": "..", "sched": "++"}


def _phase_vector(row: dict) -> dict[str, float] | None:
    phases = row.get("phase_s")
    if not isinstance(phases, dict):
        return None
    try:
        values = {phase: float(phases[phase]) for phase in PHASES}
    except (KeyError, TypeError, ValueError):
        return None
    return values if all(math.isfinite(v) and v >= 0 for v in values.values()) else None


def _total_cores(row: dict) -> int | None:
    managers = extra(row).get("manager_threads")
    if managers is None:
        return None
    source = row.get("_source", "<row>")
    try:
        workers = int(row["threads"])
        managers = int(managers)
    except (KeyError, TypeError, ValueError) as exc:
        raise DataHygieneError(f"invalid E5 thread budget at {source}") from exc
    if workers < 1 or managers < 0:
        raise DataHygieneError(f"invalid E5 thread budget at {source}")
    return workers + managers


def _bar_label(variant: tuple[str, str]) -> str:
    store, sched = variant
    if store == "serial":
        return "SER"
    return f"{STORE_CODE[store]}/{SCHED_CODE[sched]}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--out", type=Path, default=Path("paper_figs"))
    args = parser.parse_args()
    setup_style()
    output_dir(args.out)
    rows = load_runs(args.results, {"E5"})
    campaign = load_campaign(args.results)
    if campaign.get("physical_cores") is None:
        raise DataHygieneError("campaign selection is missing physical_cores")
    core_budget = int(campaign["physical_cores"])
    by_scenario = {
        "C528": [row for row in rows if str(row.get("config_name", "")).startswith("M_")],
        "C1584": [row for row in rows if str(row.get("config_name", "")).startswith("L_")],
    }

    fig, axes = plt.subplots(1, 2, figsize=(7.0, 2.85), sharey=True)
    ordered = [("central", "dynamic"), ("orderfree", "static-sa"),
               ("orderfree", "dynamic-claim"), ("orderfree", "dynamic")]
    x = np.arange(len(ordered))
    phase_inputs_partial = False
    for ax, scenario in zip(axes, ("C528", "C1584")):
        candidates = by_scenario[scenario]
        for row in candidates:
            if row.get("engine") == "parallel" and _total_cores(row) is None:
                phase_inputs_partial = True
        selected = [row for row in candidates
                    if row.get("mode") == "direct" and row.get("engine") == "parallel"
                    and _total_cores(row) == core_budget]
        variants: dict[tuple[str, str], list[dict]] = defaultdict(list)
        for row in selected:
            key = (("serial", "none") if row.get("engine") == "serial" else
                   (str(row.get("store", "")), str(row.get("sched", ""))))
            variants[key].append(row)

        plotted = False
        for index, variant in enumerate(ordered):
            group = variants.get(variant, [])
            by_rep = {}
            for row in group:
                rep = int(extra(row).get("rep", 0))
                if rep in by_rep:
                    raise RuntimeError(f"duplicate selected E5 point {scenario} {variant} rep={rep}")
                by_rep[rep] = row
            vectors = [_phase_vector(row) for row in by_rep.values()]
            vectors = [vector for vector in vectors if vector is not None]
            if len(vectors) != 5 or set(by_rep) != set(range(1, 6)):
                phase_inputs_partial = True
            if not vectors:
                continue
            plotted = True
            partial = len(vectors) != 5 or len(by_rep) != 5
            bottom = 0.0
            fractions = [{p: 100 * v[p] / sum(v.values()) for p in PHASES}
                         for v in vectors if sum(v.values()) > 0]
            if len(fractions) != len(vectors):
                phase_inputs_partial = True
            if not fractions:
                continue
            means = {p: float(np.mean([f[p] for f in fractions])) for p in PHASES}
            for phase in PHASES:
                value = means[phase]
                ax.bar(index, value, bottom=bottom, width=0.82,
                       color=PHASE_STYLE[phase], edgecolor="#333333", linewidth=0.4,
                       hatch=PHASE_HATCH[phase], label=phase if index == 0 else None)
                bottom += value
            if partial:
                ax.scatter([index], [bottom], marker="o", s=24, facecolors="white",
                           edgecolors=OKABE_ITO["vermillion"], linewidths=1.0, zorder=5)
        if plotted:
            ax.set_xticks(x, ["Central\nSticky", "Order-free\nAnnealed",
                              "Order-free\nClaim", "Order-free\nSticky"])
        else:
            no_data(ax)
        ax.text(.5, 1.02, scenario, transform=ax.transAxes, ha="center", va="bottom")
        ax.set_ylim(0, 100)
    axes[0].set_ylabel("Share of worker time (%)")
    handles, labels = axes[1].get_legend_handles_labels()
    names = {"event": "Events", "lock": "Store wait", "barrier": "Barriers",
             "drain": "Exchange", "observe": "Finalize", "sched": "Schedule"}
    if handles:
        fig.legend(handles, [names[l] for l in labels], loc="lower center", ncol=6,
                   frameon=False)
    annotate_output(fig, args.results, ("E5",), extra_partial=phase_inputs_partial)
    fig.tight_layout(rect=(0, .12, 1, 1))
    fig.savefig(args.out / "fig_e5_breakdown.pdf")
    plt.close(fig)


if __name__ == "__main__":
    main()
