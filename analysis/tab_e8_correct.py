#!/usr/bin/env python3
from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

from _common import (EXPECTED_SEEDS, mean_ci, counts_match, counts_value, extra, load_runs,
                     load_campaign, outcome_value, paired_rows,
                     unique_run_rows)


def variant_label(row: dict, max_threads: int) -> str | None:
    if row.get("engine") == "serial":
        return "serial"
    if (row.get("engine") == "parallel" and row.get("store") == "orderfree"
            and row.get("sched") == "dynamic"):
        if int(row.get("threads", 0)) == 1:
            return "parallel1"
        if int(row.get("threads", 0)) == max_threads:
            return "parallelmax"
    return None


def _paired_variant(rows: list[dict], label: str, mode: str,
                    max_threads: int) -> list[tuple[dict, dict]]:
    configs = {row.get("config_hash") for row in rows if row.get("mode") == mode}
    if len(configs) > 1:
        print(f"warning: E8 {mode}: mixed configuration hashes", file=sys.stderr)
        return []
    return paired_rows(
        rows,
        parallel_predicate=lambda row: row.get("mode") == mode
            and variant_label(row, max_threads) == label,
        serial_predicate=lambda row: row.get("mode") == mode
            and row.get("engine") == "serial",
        label=f"E8 {mode} {label}",
    )


def counts_identical(rows: list[dict], label: str, mode: str,
                     max_threads: int) -> str:
    pairs = _paired_variant(rows, label, mode, max_threads)
    by_seed = {}
    duplicate_seed = False
    for base, row in pairs:
        try:
            seed = int(row["seed"])
        except (KeyError, TypeError, ValueError):
            continue
        if seed in by_seed:
            print(f"warning: E8 {mode} {label}: duplicate seed {seed}; counts are incomplete",
                  file=sys.stderr)
            duplicate_seed = True
            continue
        by_seed[seed] = (base, row)
    missing = sorted(EXPECTED_SEEDS - set(by_seed))
    if missing or duplicate_seed:
        print(f"warning: E8 {mode} {label}: counts-identical check missing expected seed pairs "
              f"{missing}; writing \\PH{{--}}", file=sys.stderr)
        return r"\PH{TBD}"
    for seed in sorted(EXPECTED_SEEDS):
        base, row = by_seed[seed]
        if counts_value(base) is None or counts_value(row) is None:
            print(f"warning: E8 {mode} {label}: counts missing for seed {seed}; writing \\PH{{--}}",
                  file=sys.stderr)
            return r"\PH{TBD}"
        if not counts_match(base, row):
            print(f"warning: E8 {mode} {label}: counts differ at seed {seed}; writing \\PH{{--}}",
                  file=sys.stderr)
            return r"\PH{TBD}"
    return "yes"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--out", type=Path, default=Path("paper_figs"))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    rows = unique_run_rows(load_runs(args.results, {"E8"}), "E8 correctness table")
    core_budget = int(load_campaign(args.results).get("physical_cores", 16))
    cohorts = {(r.get("hostname"), r.get("git_hash"), r.get("compiler_flags"),
                extra(r).get("physical_cores")) for r in rows}
    max_threads = core_budget if len(cohorts) <= 1 else 0
    if len(cohorts) > 1:
        print("warning: E8 rows span multiple host/build/core cohorts; max-thread cells are incomplete",
              file=sys.stderr)
    lines = [r"\begin{tabular}{@{}llrr@{}}", r"\toprule",
             rf"Mode & Measure & Serial mean & $\Delta$ at {max_threads} cores \\", r"\midrule"]
    for mode, metric, name, scale, digits in (
            ("direct", "qber", r"QBER (\%)", 100, 4),
            ("direct", "sifted_bits", "Key (Mbit)", 1e-6, 2),
            ("memory", "fidelity_deferred_mean", r"Terminal $F$", 1, 5)):
        pairs = _paired_variant(rows, "parallelmax", mode, max_threads)
        seeds = [int(par["seed"]) for _, par in pairs]
        means = delta = r"\PH{TBD}"
        values = []
        if set(seeds) == EXPECTED_SEEDS and len(seeds) == len(EXPECTED_SEEDS):
            for serial, parallel in pairs:
                try:
                    observations = [(counts_value(r)[metric] if metric == "sifted_bits" else
                                     outcome_value(r, metric)) for r in (serial, parallel)]
                    left, right = [float(value) * scale for value in observations]
                except (KeyError, TypeError, ValueError):
                    break
                if not (math.isfinite(left) and math.isfinite(right)):
                    break
                values.append((left, right))
        if len(values) == len(EXPECTED_SEEDS):
            means = f"{sum(v[0] for v in values)/len(values):.{digits}f}"
            diffs = [right-left for left, right in values]
            center, half = mean_ci(diffs)
            if any(diffs):
                exponent = math.floor(math.log10(max(abs(center), half)))
                factor = 10 ** exponent
                delta = rf"$({center/factor:.2f}\pm{half/factor:.2f})\,10^{{{exponent}}}$"
            else:
                delta = "0 (exact)"
        lines.append(f"{mode.capitalize()} & {name} & {means} & {delta}" + r" \\")
    lines.append(r"\midrule")
    for mode in ("direct", "memory"):
        pairs = _paired_variant(rows, "parallelmax", mode, max_threads)
        check = counts_identical(rows, "parallelmax", mode, max_threads)
        score = (f"{sum(s['events'] == p['events'] for s, p in pairs)}/{len(EXPECTED_SEEDS)}"
                 if check == "yes" else r"\PH{TBD}")
        lines.append(f"{mode.capitalize()} & " + r"\multicolumn{2}{l}{Seeds matching all counts} & "
                     + score + r" \\")
    lines.extend([r"\bottomrule", r"\end{tabular}", ""])
    (args.out / "tab_e8_correct.tex").write_text("\n".join(lines), encoding="utf-8")
    if not rows:
        print("warning: no E8 result lines; table cells are placeholders", file=sys.stderr)


if __name__ == "__main__":
    main()
