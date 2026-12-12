#!/usr/bin/env python3
from __future__ import annotations

import argparse
import math
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median

from _common import (derived_value, extra, load_runs, number, paper_scenario,
                     repetition_incomplete, timing_metadata_note,
                     unique_run_rows)

SCENARIOS = {"S": "C144", "M": "C528", "L": "C1584"}
MODES = ("direct", "memory")


def fmt_rate(value: float | None) -> str:
    if value is None:
        return r"\PH{TBD}"
    if value >= 1e9:
        return f"${value / 1e9:g}\\,\\mathrm{{GHz}}$"
    if value >= 1e6:
        return f"${value / 1e6:g}\\,\\mathrm{{MHz}}$"
    if value >= 1e3:
        return f"${value / 1e3:g}\\,\\mathrm{{kHz}}$"
    return f"${value:g}\\,\\mathrm{{Hz}}$"


def workload_samples(rows: list[dict], *, warn: bool = True) -> dict[
        tuple[str, str], tuple[float | None, float | None]]:
    # The workload table describes the full configured runs; E1 contains the
    # selected serial metadata and full-horizon event/window metrics.
    rows = unique_run_rows([row for row in rows if row.get("_experiment") == "E1"],
                           "E1 workload table")
    grouped = defaultdict(lambda: ([], []))
    cohorts = defaultdict(set)
    for row in rows:
        if row.get("engine") != "serial":
            continue
        scenario = paper_scenario(str(row.get("config_name", "")))
        mode = str(row.get("mode", ""))
        if scenario not in SCENARIOS.values() or mode not in MODES:
            continue
        rates, windows = grouped[(scenario, mode)]
        cohorts[(scenario, mode)].add((row.get("hostname"), row.get("git_hash"),
                                      row.get("compiler_flags"), row.get("config_hash")))
        try:
            rep = int(extra(row)["rep"])
        except (KeyError, TypeError, ValueError):
            continue
        for value, samples in ((extra(row).get("source_rate_hz"), rates),
                               (derived_value(row, "events_per_window"), windows)):
            try:
                value = float(value)
            except (TypeError, ValueError):
                continue
            if math.isfinite(value) and value >= 0:
                samples.append((rep, value))

    result = {}
    for scenario in SCENARIOS.values():
        for mode in MODES:
            key = (scenario, mode)
            cohort_partial = len(cohorts[key]) > 1
            if warn and cohort_partial:
                print(f"warning: E1 workload {scenario} {mode}: mixed host/build/config identities",
                      file=sys.stderr)
            values = []
            for label, samples in zip(("workload rate", "events/window"), grouped[key]):
                partial = repetition_incomplete(
                    f"E1 {label} {scenario} {mode}", (rep for rep, _ in samples), {1}, warn=warn)
                values.append(None if partial or cohort_partial else median(
                    value for _, value in samples))
            result[key] = (values[0], values[1])
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--out", type=Path, default=Path("paper_figs"))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    rows = load_runs(args.results, {"E1"})
    lines = [r"\begin{tabular}{@{}llrr@{}}", r"\toprule",
             r"Scenario & Mode & Pair rate & Events / window \\", r"\midrule"]
    for (scenario, mode), (rate, windows) in workload_samples(rows).items():
        rate_cell = fmt_rate(rate) if rate is not None else r"\PH{PARTIAL}"
        window_cell = number(windows, 1) if windows is not None else r"\PH{PARTIAL}"
        lines.append(f"{scenario} & {mode} & {rate_cell} & {window_cell} " + r"\\")
    timing_rows = load_runs(args.results, {"E3"})
    lines += [r"\bottomrule", r"\end{tabular}",
              r"\par\noindent Workload metrics use selected full-horizon E1 runs; " +
              timing_metadata_note(timing_rows, "E3"), ""]
    lines.insert(0, "% Pair rate and event/window values are from the selected full-horizon E1 serial runs.")
    (args.out / "tab_workloads_fill.tex").write_text("\n".join(lines), encoding="utf-8")
    if not rows:
        print("warning: no selected E1 result lines; workload table contains placeholders", file=sys.stderr)


if __name__ == "__main__":
    main()
