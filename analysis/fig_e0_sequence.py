#!/usr/bin/env python3
"""Optional E0 plot. No file is written unless E0 results exist."""
from __future__ import annotations

import argparse
from collections import defaultdict
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

from _common import (OKABE_ITO, annotate_output, extra, load_runs, output_dir,
                     repetition_incomplete, setup_style, unique_run_rows)


EXPECTED_E0_REPS = set(range(1, 4))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--out", type=Path, default=Path("paper_figs"))
    args = parser.parse_args()
    rows = unique_run_rows(load_runs(args.results, {"E0"}), "E0 sequence scaling")
    if not rows:
        if args.out.is_dir():
            (args.out / "fig_e0_sequence.pdf").unlink(missing_ok=True)
        return
    cohorts = {(row.get("hostname"), row.get("git_hash"), row.get("compiler_flags"))
               for row in rows}
    if len(cohorts) > 1:
        import sys
        print("warning: E0 rows span multiple host/build/config identities; omitting figure",
              file=sys.stderr)
        return
    setup_style()
    output_dir(args.out)
    times = defaultdict(lambda: defaultdict(list))
    for row in rows:
        try:
            topology = str(extra(row).get("topology", row.get("config_name", "E0")))
            times[topology][int(row["threads"])].append(
                (int(extra(row)["rep"]), float(row["wall_s"])))
        except (KeyError, ValueError, TypeError):
            continue
    if not times:
        return

    fig, ax = plt.subplots(figsize=(3.33, 2.3))
    partial_values = []
    colors = (OKABE_ITO["purple"], OKABE_ITO["blue"])
    markers = ("o", "s")
    labels = {"linear": "Linear (32 routers)", "ring": "Ring (32 routers)"}
    for index, (topology, by_threads) in enumerate(sorted(times.items())):
        medians = {}
        partial = {}
        for threads, samples in by_threads.items():
            partial[threads] = repetition_incomplete(
                f"E0 {topology} T={threads}", [rep for rep, _ in samples], EXPECTED_E0_REPS)
            partial_values.append(partial[threads])
            medians[threads] = float(np.median([wall for _rep, wall in samples]))
        base = medians[min(medians)]
        xs = sorted(by_threads)
        ys = [base / medians[x] for x in xs]
        color = colors[index % len(colors)]
        marker = markers[index % len(markers)]
        ax.plot(xs, ys, color=color, linewidth=1.1,
                label=labels.get(topology, topology.replace("_", " ")))
        for x, y in zip(xs, ys):
            ax.scatter([x], [y], color="white" if partial[x] else color,
                       edgecolors=color, marker=marker, s=18, zorder=4)
    ax.set_xlabel("Processes")
    ax.set_ylabel("Self-relative speedup")
    ax.legend(frameon=False)
    annotate_output(fig, args.results, ("E0",), extra_partial=any(partial_values))
    fig.tight_layout(pad=0.7)
    fig.savefig(args.out / "fig_e0_sequence.pdf")
    plt.close(fig)


if __name__ == "__main__":
    main()
