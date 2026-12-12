#!/usr/bin/env python3
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import matplotlib.pyplot as plt

from _common import (OKABE_ITO, annotate_output, e9_bias_statistics, extra,
                     load_campaign, load_runs, no_data, output_dir, setup_style)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--out", type=Path, default=Path("paper_figs"))
    args = parser.parse_args()
    setup_style()
    output_dir(args.out)
    rows = load_runs(args.results, {"E9"})
    max_threads = int(load_campaign(args.results).get("physical_cores", 0))
    host_builds = {(row.get("hostname"), row.get("git_hash"), row.get("compiler_flags"),
                    extra(row).get("physical_cores")) for row in rows}
    if not max_threads or len(host_builds) > 1:
        max_threads = 0
    if len(host_builds) > 1:
        print("warning: E9 rows span multiple host/build/core identities; bias points are incomplete",
              file=sys.stderr)
    statistics = e9_bias_statistics(rows, max_threads)
    outcome_inputs_partial = any(item["partial"] for item in statistics.values())

    fig, axes = plt.subplots(1, 2, figsize=(7.0, 2.65), sharey=True)
    styles = {
        "naive": (OKABE_ITO["vermillion"], "o", "Delivery-time"),
        "deferred": (OKABE_ITO["blue"], "o", "Terminal"),
    }
    for ax, (scenario, label) in zip(axes, (("micro_race", "Micro-race"),
                                             ("M_memory", "C528 memory"))):
        has_data = False
        for obs, (color, marker, legend_label) in styles.items():
            points = []
            for cutoff in (10, 20, 50, 100, 200):
                metric = "race_naive" if obs == "naive" else "race_deferred"
                item = statistics[(scenario, cutoff, metric)]
                if item["mean"] is not None:
                    points.append((cutoff, item["mean"], item["ci"], item["partial"], item["n"]))
            if points:
                has_data = True
                ax.plot([p[0] for p in points], [p[1] for p in points],
                        color=color, linestyle="-" if obs == "naive" else "--",
                        linewidth=1.1, label=legend_label)
                for cutoff, center, half, partial, n in points:
                    if half is not None:
                        ax.errorbar([cutoff], [center], yerr=[half], color=color,
                                    linewidth=0.7, capsize=2)
                    ax.scatter([cutoff], [center], facecolors="white" if partial else color,
                               edgecolors=color, marker=marker, s=18, zorder=4)
                    if partial:
                        ax.annotate(f"{n}/20", (cutoff, center), xytext=(2, 3),
                                    textcoords="offset points", fontsize=8)
        if has_data:
            ax.axhline(0, color="#666666", linewidth=0.7, linestyle=":")
            ax.set_xscale("log")
            ax.set_xticks((10, 20, 50, 100, 200), ("10", "20", "50", "100", "200"))
            ax.text(0.0, 1.02, label, transform=ax.transAxes, va="bottom", fontweight="bold")
        else:
            no_data(ax)
            ax.text(0.0, 1.02, label, transform=ax.transAxes, va="bottom", fontweight="bold")
        ax.set_xlabel(r"Cutoff $\tau$ (ms)")
    axes[0].set_ylabel("Fidelity, parallel $-$ serial")
    handles, labels = axes[1].get_legend_handles_labels()
    if handles:
        fig.legend(handles, labels, loc="lower center", ncol=2,
                   bbox_to_anchor=(0.5, 0.045), frameon=False)
    annotate_output(fig, args.results, ("E9",), extra_partial=outcome_inputs_partial)
    fig.tight_layout(rect=(0, 0.14, 1, 1), pad=0.8)
    fig.savefig(args.out / "fig_e9_bias.pdf")
    plt.close(fig)
    if not any(item["n"] for item in statistics.values()):
        print("warning: no paired E9 outcome rows; bias panels have no data", file=sys.stderr)


if __name__ == "__main__":
    main()
