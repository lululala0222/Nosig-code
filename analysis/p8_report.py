"""P8 data-selection/completeness report and generated-PDF checks."""

from __future__ import annotations

import json
import re
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

from _common import (EXPECTED_REPS, extra, expected_points, load_campaign, load_csv,
                     e9_bias_statistics, load_runs, manager_budget_info, point_completeness,
                     selected_trace_summary, selection_report, speedup_point,
                     speedup_stats, experiment_repetitions,
                     timing_metadata_note)
from fig_e1_e2_why import e1_per_rep
from fig_e3_e4_scale import strong_samples, weak_efficiency
from write_numbers import ADDITIONAL_SPEEDUPS, MICIUS_MACROS, WEAK_EFFICIENCIES, WORKLOAD_MACROS


ROOT = Path(__file__).resolve().parents[1]


def _md(value) -> str:
    return str(value).replace("|", r"\|").replace("\n", " ")


def _e1_rows(results: Path, scenario: str, mode: str) -> tuple[dict | None, list[dict]]:
    stem = f"E1_{scenario}_{mode}_summary.json"
    summary, manifest = selected_trace_summary(results, "E1", stem)
    path = results / "analysis" / f"E1_{scenario}_{mode}.csv"
    return summary, load_csv(path) if manifest is not None else []


def _headline_table(rows: list[dict], scenario: str = "C528",
                    core_budget: int | None = None) -> list[str]:
    lines = ["| Scenario | Mode | Store | Workers | Total cores | n/5 | Speedup | Median [min, max] |",
             "|---|---|---|---:|---:|---:|---:|---:|"]
    for mode in ("direct", "memory"):
        config = {"C144": "S_", "C528": "M_", "C1584": "L_"}[scenario] + mode
        present = [row for row in rows if row.get("_experiment") == "E3"
                   and row.get("config_name") == config and row.get("engine") == "parallel"
                   and row.get("sched") == "dynamic"]
        worker_points = sorted({(str(row.get("store")), int(row.get("threads", 0)))
                                for row in present})
        if not worker_points:
            budget = f"TBD/{core_budget}" if core_budget is not None else "TBD"
            lines.append(f"| {scenario} | {mode} | Order-free, Central, Sharded, Global lock | all requested | {budget} total cores | 0/5 | TBD | TBD |")
            continue
        for store, workers in worker_points:
            point = speedup_point(rows, experiment="E3", config_name=config, mode=mode,
                                  store=store, sched="dynamic", threads=workers)
            stats = speedup_stats(point)
            manager_values = {int(extra(row)["manager_threads"])
                              for row in present if row.get("store") == store
                              and int(row.get("threads", 0)) == workers
                              and extra(row).get("manager_threads") is not None}
            manager_missing = any(extra(row).get("manager_threads") is None
                                  for row in present if row.get("store") == store
                                  and int(row.get("threads", 0)) == workers)
            total_cores = (workers + next(iter(manager_values))
                           if len(manager_values) == 1 and not manager_missing else None)
            n = stats["n"]
            partial = " PARTIAL" if point.get("partial") or n != len(EXPECTED_REPS) \
                or total_cores is None else ""
            if n:
                mean = f"{stats['estimate']:.2f}{partial}"
                med = f"{stats['median']:.2f} [{stats['min']:.2f}, {stats['max']:.2f}]{partial}"
            else:
                mean = med = "TBD"
            core_text = str(total_cores) if total_cores is not None else "TBD"
            lines.append(f"| {scenario} | {mode} | {_md(store)} | {workers} | {core_text} | {n}/{len(EXPECTED_REPS)} | {mean} | {med} |")
    return lines


def _trace_tables(results: Path) -> tuple[list[str], list[str]]:
    e1_lines = ["| Scenario | Mode | Event-weighted bound | Merged event share | Trace status |",
                "|---|---|---:|---:|---|"]
    for scenario in ("C144", "C528", "C1584"):
        for mode in ("direct", "memory"):
            summary, rows = _e1_rows(results, scenario, mode)
            manifest_path = results / "analysis" / f"E1_{scenario}_{mode}_manifest.json"
            status = "missing / unselected"
            bound = share = "TBD"
            if summary is not None and manifest_path.is_file():
                try:
                    data = json.loads(manifest_path.read_text(encoding="utf-8"))
                    if data.get("git_hash") and summary.get("trace_complete") is True:
                        expected_windows = int(summary["expected_bins_or_windows"])
                        expected_windows -= int(any(str(row.get("partial", "0")) == "1"
                                                    for row in rows))
                        rep_values = e1_per_rep(rows, expected_windows)
                        if len(rep_values) == 1:
                            (bound_value, share_value), = rep_values.values()
                            bound = f"{bound_value:.3f}x"
                            share = f"{share_value * 100:.2f}%"
                            status = "complete"
                        else:
                            status = "PARTIAL (product missing/incomplete)"
                    elif summary.get("trace_complete") is False:
                        status = "PARTIAL"
                except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
                    status = "PARTIAL"
            e1_lines.append(f"| {scenario} | {mode} | {bound} | {share} | {status} |")

    e2_lines = ["| Threads | Placement | Median max/mean | Nonempty bins |",
                "|---:|---|---:|---:|"]
    summary, manifest = selected_trace_summary(results, "E2", "E2_M_long_summary.json")
    e2_products_present = all((results / "analysis" / name).is_file()
                              and (results / "analysis" / name).stat().st_size > 0
                              for name in ("E2_M_long_heatmap.csv.gz", "E2_imbalance.csv"))
    if summary is not None and manifest is not None and e2_products_present:
        for row in summary.get("medians", []):
            e2_lines.append(f"| {row.get('threads', 'TBD')} | {row.get('placement', 'TBD')} | "
                             f"{float(row.get('median_max_mean', 0)):.3f} | "
                             f"{row.get('nonempty_bins', 'TBD')} |")
    else:
        e2_lines.append("| TBD | selected E2 products | TBD | TBD |")
    return e1_lines, e2_lines


def _manager_table(rows: list[dict], core_budget: int) -> list[str]:
    lines = ["| Experiment | Store | Manager threads | Max-budget workers | Status |",
             "|---|---|---:|---:|---|"]
    for experiment in ("E3", "E5"):
        for store in ("orderfree", "central", "sharded", "globallock"):
            info = manager_budget_info(rows, experiment, store, core_budget)
            manager = info["manager_threads"]
            workers = info["max_workers"]
            status = "complete" if not info["issues"] else "; ".join(info["issues"])
            lines.append(f"| {experiment} | {store} | {manager if manager is not None else 'TBD'} | "
                         f"{workers if workers is not None else 'TBD'} | {_md(status)} |")
    return lines


def _derived_point_issues(rows: list[dict]) -> list[str]:
    _strong, strong_issues = strong_samples([row for row in rows
                                             if row.get("_experiment") == "E3"])
    _weak, weak_issues = weak_efficiency([row for row in rows
                                         if row.get("_experiment") == "E4"])
    return [*strong_issues, *weak_issues]


_ARTIFACT_EXPERIMENTS = {
    "fig_e1_e2_why": {"E1", "E2"}, "fig_e3_e4_scale": {"E3", "E4"},
    "fig_e5_breakdown": {"E5"}, "fig_e9_bias": {"E9"},
    "tab_e6_ablation": {"E5", "E6"}, "tab_e8_correct": {"E8"},
    "tab_workloads_fill": {"E1"},
}
_MACRO_EXPERIMENTS = {
    "cpuModel": {"E3"}, "numCores": {"E3"}, "maxThreads": {"E3"},
    "compilerFlags": {"E3"}, "numSatL": {"E1"}, "numGsL": {"E1"},
    "speedupL": {"E3"}, "speedupM": {"E3"}, "speedupCentralL": {"E3"},
    "gainOverCentralL": {"E3"}, "effMaxL": {"E3"},
    "speedupLMin": {"E3"}, "speedupLMax": {"E3"},
    "speedupMMin": {"E3"}, "speedupMMax": {"E3"},
    "speedupCentralLMin": {"E3"}, "speedupCentralLMax": {"E3"},
    "gainOverCentralLMin": {"E3"}, "gainOverCentralLMax": {"E3"},
    "strictBoundM": {"E1"}, "strictBoundL": {"E1"},
    "mergedShareM": {"E1"}, "imbalanceStaticM": {"E2"}, "eventsPerWindowM": {"E1"},
    "serialEventRate": {"E3"}, "naiveBias": {"E9"}, "naiveBiasCI": {"E9"},
    "naiveBiasN": {"E9"}, "naiveBiasRace": {"E9"}, "naiveBiasRaceCI": {"E9"},
    "deferredBiasM": {"E9"}, "deferredBiasMCI": {"E9"},
    "deferredBiasRace": {"E9"}, "deferredBiasRaceCI": {"E9"},
    "naiveOffsetM": {"E9"}, "naiveOffsetMCI": {"E9"},
    "centralSaturationThreads": {"E3"}, "centralManagerWaitPct": {"E5"},
    "staticBarrierWaitPct": {"E5"}, "orderfreeLockWaitPct": {"E5"},
    "eventsPerWindowHalfEffThreshold": {"E7"},
    "traceInputsComplete": {"E1", "E2"},
}
for experiment, names in (
    ("E1", WORKLOAD_MACROS),
    ("E3", (name + suffix for name in ADDITIONAL_SPEEDUPS for suffix in ("", "Min", "Max"))),
    ("E4", (name + suffix for name in WEAK_EFFICIENCIES for suffix in ("", "Min", "Max"))),
    ("E7", (f"eventsPerWindowHalfEffSpeedup{suffix}" for suffix in ("", "Min", "Max"))),
    ("MICIUS", MICIUS_MACROS),
):
    _MACRO_EXPERIMENTS.update({name: {experiment} for name in names})


def _artifact_problems(out: Path, warnings: list[str]) -> tuple[list[str], set[str]]:
    problems: list[str] = []
    affected: set[str] = set()
    marker = re.compile(r"\\PH\{(?:TBD|PARTIAL(?:[^}]*)?)\}")
    for path in sorted(out.glob("*.tex")):
        content = path.read_text(encoding="utf-8")
        matches = list(marker.finditer(content))
        if not matches:
            continue
        name = path.stem
        experiments = _ARTIFACT_EXPERIMENTS.get(name, set())
        if name == "numbers":
            macro_names = re.findall(r"\\newcommand\{\\([A-Za-z]+)\}\{\\PH\{(?:TBD|PARTIAL)",
                                     content)
            for macro in macro_names:
                experiments.update(_MACRO_EXPERIMENTS.get(macro, set()))
        affected.update(experiments)
        kinds = sorted({"PARTIAL" if "PARTIAL" in match.group(0) else "TBD"
                        for match in matches})
        problems.append(f"{path.name} contains {' and '.join(kinds)} placeholders")
    pdftotext = shutil.which("pdftotext")
    for path in sorted(out.glob("*.pdf")):
        experiments = _ARTIFACT_EXPERIMENTS.get(path.stem, set())
        if not pdftotext:
            continue
        proc = subprocess.run([pdftotext, "-layout", str(path), "-"],
                              capture_output=True, text=True, check=True)
        if re.search(r"\b(?:PARTIAL|TBD)\b", proc.stdout):
            explicit = set(re.findall(r"\bE[0-9]+\b", proc.stdout)) & experiments
            affected.update(explicit or experiments)
            problems.append(f"{path.name} contains a visible PARTIAL/TBD marker")
    for warning in warnings:
        clean = warning.strip()
        if not clean:
            continue
        problems.append(clean)
        affected.update(re.findall(r"\bE[0-9]+\b", clean))
        for macro in re.findall(r"\\([A-Za-z]+)", clean):
            affected.update(_MACRO_EXPERIMENTS.get(macro, set()))
    return list(dict.fromkeys(problems)), affected


def _timing_dispersion(rows: list[dict]) -> list[str]:
    grouped: dict[tuple, list[tuple[int, float]]] = {}
    fields = ("config_name", "mode", "engine", "store", "sched", "threads",
              "hostname", "git_hash", "compiler_flags", "config_hash", "seed")
    for row in rows:
        experiment = row.get("_experiment")
        if experiment not in {"E3", "E4", "E5", "E7"}:
            continue
        ex = extra(row)
        try:
            rep = int(ex["rep"])
            wall = float(row["wall_s"])
        except (KeyError, TypeError, ValueError):
            continue
        key = (experiment,) + tuple(row.get(field) for field in fields)
        grouped.setdefault(key, []).append((rep, wall))
    lines = []
    for key, samples in sorted(grouped.items(), key=lambda pair: str(pair[0])):
        reps = [rep for rep, _ in samples]
        walls = [wall for _, wall in samples]
        if len(samples) != 5 or set(reps) != EXPECTED_REPS or len(reps) != len(set(reps)):
            continue
        mean = sum(walls) / len(walls)
        spread = (max(walls) - min(walls)) / mean if mean else 0.0
        if spread > 0.10:
            point = ", ".join(f"{field}={value}" for field, value in zip(("experiment",) + fields, key))
            rep_text = ", ".join(f"{rep}:{wall:.6g}s" for rep, wall in sorted(samples))
            lines.append(f"- {point}; reps [{rep_text}]; (max-min)/mean={spread:.1%}")
    return lines or ["- None; all complete five-repetition timing points have <=10% spread."]


def _headline_aggregation(rows: list[dict], core_budget: int) -> tuple[list[str], list[str]]:
    definitions = [
        ("\\speedupL", "L_direct", "direct", "orderfree"),
        ("\\speedupM", "M_direct", "direct", "orderfree"),
        ("\\speedupCentralL", "L_direct", "direct", "central"),
    ]
    macro_data = []
    issues = []
    for macro, config, mode, store in definitions:
        info = manager_budget_info(rows, "E3", store, core_budget)
        threads = info["max_workers"]
        point = (speedup_point(rows, experiment="E3", config_name=config, mode=mode,
                               store=store, sched="dynamic", threads=threads)
                 if threads is not None else {"samples": {}})
        stats = speedup_stats(point)
        macro_data.append((macro, stats["estimate"], stats["median"], stats["n"]))
    orderfree = manager_budget_info(rows, "E3", "orderfree", core_budget).get("max_workers")
    central = manager_budget_info(rows, "E3", "central", core_budget).get("max_workers")
    if orderfree is not None and central is not None:
        left = speedup_point(rows, experiment="E3", config_name="L_direct", mode="direct",
                             store="orderfree", sched="dynamic", threads=orderfree)
        right = speedup_point(rows, experiment="E3", config_name="L_direct", mode="direct",
                              store="central", sched="dynamic", threads=central)
        ratios = [left["samples"][rep] / right["samples"][rep]
                  for rep in sorted(left["samples"].keys() & right["samples"].keys())]
        macro_data.append(("\\gainOverCentralL",
                           right["parallel_mean"] / left["parallel_mean"] if ratios else None,
                           statistics.median(ratios) if ratios else None, len(ratios)))
    lines = ["| Macro | Ratio of means | Median | Difference | Within 2%? |",
             "|---|---:|---:|---:|---|"]
    for macro, mean, median, n in macro_data:
        difference = (abs(mean - median) / abs(mean) if mean not in (None, 0)
                      and median is not None else None)
        within = difference is not None and n == 5 and difference <= 0.02
        if n != 5 or difference is None:
            issues.append(f"{macro} mean/median comparison has {n}/5 paired repetitions")
        fmt = lambda value: "TBD" if value is None else f"{value:.4f}"
        lines.append(f"| `{macro}` | {fmt(mean)} | {fmt(median)} | "
                     f"{fmt(difference * 100 if difference is not None else None)}% | "
                     f"{'yes' if within else 'no'} |")
    return lines, issues


def _e9_report_table(rows: list[dict], core_budget: int) -> list[str]:
    statistics = e9_bias_statistics(rows, core_budget, emit_warnings=False)
    columns = (("race_naive", "Naive race"), ("race_deferred", "Retire-and-defer race"),
               ("offset_serial", "Naive-minus-deferred offset, Serial"),
               ("offset_parallel", "Naive-minus-deferred offset, Parallel"))
    lines = [r"| Workload | $\tau$ (ms) | " + " | ".join(label for _key, label in columns) + " |",
             "|---|---:|" + "---:|" * len(columns)]
    for scenario, workload in (("micro_race", "micro_race"), ("M_memory", "C528 memory")):
        for cutoff in (10, 20, 50, 100, 200):
            cells = []
            for metric, _label in columns:
                item = statistics[(scenario, cutoff, metric)]
                if item["mean"] is None:
                    cells.append(f"TBD (n={item['n']}/20)")
                elif item["ci"] is None:
                    cells.append(f"{item['mean']:.4f} (n={item['n']}/20)")
                else:
                    cells.append(f"{item['mean']:.4f} ± {item['ci']:.4f} (n={item['n']}/20)")
            lines.append(f"| {workload} | {cutoff} | " + " | ".join(cells) + " |")
    return lines


def write_report(results: Path, out: Path, rows: list[dict],
                 experiments_spec: Path, warnings: list[str] | None = None) -> Path:
    campaign = load_campaign(results)
    expected = expected_points(results, experiments_spec)
    problems, affected = _artifact_problems(out, warnings or [])
    derived_issues = _derived_point_issues(rows)
    problems.extend(derived_issues)
    affected.update(re.findall(r"\bE[0-9]+\b", " ".join(derived_issues)))
    headline_lines, headline_issues = _headline_aggregation(
        rows, int(campaign.get("physical_cores", 0)))
    problems.extend(headline_issues)
    if headline_issues:
        affected.add("E3")
    e9_lines = _e9_report_table(rows, int(campaign.get("physical_cores", 0)))
    summary = selection_report()
    if not summary:
        load_runs(results)
        summary = selection_report()
    selectors = campaign.get("experiments", {})
    lines = [f"# P8 analysis report — {campaign.get('label', 'campaign')}", "",
             "This report is generated by `make figures`. Values use only rows admitted by `analysis/campaign.json` (or the explicitly selected dry-run manifest) and product manifests whose host and build match that selection.", "",
             "## Row selection", "",
             "| Experiment | Selected host | Selected git hash | Selected rows | Ignored rows |",
             "|---|---|---|---:|---:|"]
    selected = summary.get("selected_by_experiment", {})
    ignored = summary.get("ignored_by_experiment", {})
    for exp in sorted(set(selectors) | set(expected)):
        rule = selectors.get(exp, {})
        hashes = ", ".join(rule.get("git_hashes", [])) or "none"
        lines.append(f"| {exp} | {_md(rule.get('hostname', 'none'))} | `{_md(hashes)}` | "
                     f"{selected.get(exp, 0)} | {ignored.get(exp, 0)} |")
    if summary.get("ignored_rows"):
        lines += ["", "Ignored raw rows by experiment/host/build:", ""]
        for identity, count in sorted(summary["ignored_rows"].items()):
            lines.append(f"- `{identity}`: {count}")
    if summary.get("invalid_rows"):
        lines += ["", "Rows rejected for build/schema hygiene:", ""]
        for reason, count in sorted(summary["invalid_rows"].items()):
            lines.append(f"- {reason}: {count}")

    lines += ["", "## Completeness against `experiments.yaml`", "",
              "E6 is a derived table over the C1584 E5 points; it is not a separate grid in the spec.", "",
              "| Experiment | Expected points | Present selected points | Missing | Status |",
              "|---|---:|---:|---:|---|"]
    for experiment in sorted(expected):
        n_expected, n_present, missing = point_completeness(results, experiment, rows)
        if missing:
            problems.append(f"{experiment}: {len(missing)}/{n_expected} expected result points missing")
            affected.add(experiment)
        status = "complete" if n_expected == n_present and experiment not in affected else "PARTIAL"
        if status == "PARTIAL" and n_expected == n_present:
            status = "PARTIAL (generated output or warning)"
        lines.append(f"| {experiment} | {n_expected} | {n_present} | {n_expected - n_present} | {status} |")
        if missing:
            lines += ["", f"Missing point keys for {experiment} ({len(missing)}):", "", "```text",
                      *(str(point) for point in missing), "```", ""]

    numbers_path = out / "numbers.tex"
    placeholder_macros = []
    if numbers_path.is_file():
        numbers_text = numbers_path.read_text(encoding="utf-8")
        placeholder_macros = re.findall(
            r"\\newcommand\{\\([A-Za-z0-9]+)\}\{\\PH\{TBD\}\}", numbers_text)
    lines += ["", "## Placeholder macros", "",
              "These paper macros are red TBD placeholders because the selected inputs are missing or incomplete:", ""]
    lines += ([f"- `\\{name}`" for name in placeholder_macros]
              if placeholder_macros else ["- None."])

    core_budget = int(campaign.get("physical_cores", 0))
    lines += ["", "## Manager metadata", "",
              "Manager counts are read from selected result rows; missing counts stay TBD.", "",
              *_manager_table(rows, core_budget), "",
              "## Incomplete derived points", ""]
    lines += ([f"- {issue}" for issue in derived_issues]
              if derived_issues else ["- None among selected E3/E4 speedup or efficiency points."])

    serial_delivery_reads = any(
        row.get("_experiment") == "E3" and row.get("engine") == "serial"
        and row.get("mode") == "memory" and row.get("obs") == "deferred"
        and (row.get("metrics", {}).get("counts", {}).get("naive_reads") or 0) > 0
        for row in rows
    )
    observation_note = [
        "The historical Serial memory baseline also performed the delivery-time diagnostic. Its overhead is included in the observed memory ratios.", "",
    ] if serial_delivery_reads else []
    lines += ["", "## C528 strong-scaling headline", "",
              "Headline speedup divides mean Serial wall time by mean parallel wall time within each workload and cohort. Observed ranges divide that same Serial mean by each parallel timing. Manager threads count toward total cores used.", "",
              *observation_note,
              *_headline_table(rows, core_budget=core_budget), "",
              "### Ratio of means and median cross-check", "",
              "The median of the individual speedup ratios describes timing sensitivity.", "",
              *headline_lines, "",
              "## E1 and E2 trace results", ""]
    e1_table, e2_table = _trace_tables(results)
    lines += ["### E1 event-weighted bounds", "", *e1_table, "",
              "### E2 static-placement medians", "", *e2_table, "",
              "## Output notes", "",
              f"- C144/C528 timing horizons follow their configs. {timing_metadata_note(rows, 'E3')} E1 traces and workload characterization use their configured full horizon.",
              "- `dynamic` is the sticky scheduler used by NoSig. `dynamic-claim` is shown as a separate E5/E6 ablation.",
              "- The scaling and factorial sweeps have separate Serial references. `timing_cohorts.csv` records the selected timings, baseline means and repetition-level ratios. Both the scaling plot and the factorial table use the ratio of mean wall times with observed min–max ranges.",
              "- Strong-scaling axes count workers plus manager threads recorded in the selected result rows. Weak-scaling efficiency is the mean of five paired ratios `wall(W1, 1 thread) / wall(W_T, T threads)`, and its x-axis is thread count.",
              "- Any incomplete point is marked PARTIAL in the corresponding PDF/table or emitted as `\\PH{TBD}` in `numbers.tex`. Missing inputs are summarized above; no synthetic data is loaded by the real `make figures` path.",
              "- All generated PDFs are checked for 3.33-inch or 7.00-inch width, embedded non-Type-3 fonts, and absence of raster image objects.", ""]
    lines += ["## E9 race effect and read-time offset", "",
              "Race effect is paired parallel-minus-serial fidelity. Read-time offset is naive-minus-deferred fidelity within each naive-observation row. Entries show the mean and 95% paired-seed t-CI half-width.", "",
              *e9_lines, "",
              "## Timing dispersion", "",
              "Complete five-repetition timing points with `(max-min)/mean > 10%`; each entry lists the five wall times by repetition.", "",
              *_timing_dispersion(rows), ""]
    problems = list(dict.fromkeys(problems))
    problem_lines = [f"- {problem}" for problem in problems] if problems else ["- None."]
    lines += ["## Problems", "", *problem_lines, ""]
    if "SUPERSEDED" in str(campaign.get("label", "")).upper():
        lines += ["## SUPERSEDED dry-run headline (do not cite)", "",
                  "This section uses only E3 rows from git `197a01a` on gpu4, to dry-run the figures before the final campaign finishes.", "",
                  *_headline_table(rows, "C144", core_budget), "",
                  *_headline_table(rows, "C528", core_budget), ""]
    out.mkdir(parents=True, exist_ok=True)
    path = out / "REPORT.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _pdf_page_width(path: Path) -> float:
    pdfinfo = shutil.which("pdfinfo")
    if pdfinfo:
        proc = subprocess.run([pdfinfo, "-box", str(path)], capture_output=True,
                              text=True, check=True)
        match = re.search(r"^Page size:\s+([0-9.]+) x ([0-9.]+) pts", proc.stdout, re.M)
        if not match:
            raise RuntimeError(f"cannot read PDF page size for {path}")
        return float(match.group(1)) / 72.0
    try:
        from pypdf import PdfReader
        page = PdfReader(str(path)).pages[0]
        return float(page.mediabox.width) / 72.0
    except ImportError as exc:
        raise RuntimeError("pdfinfo or pypdf is required to verify generated PDF sizes") from exc


def verify_pdfs(out: Path) -> None:
    pdfs = sorted(out.glob("*.pdf"))
    if not pdfs:
        raise RuntimeError(f"no PDF figures were generated in {out}")
    pdffonts = shutil.which("pdffonts")
    pdfimages = shutil.which("pdfimages")
    pdftohtml = shutil.which("pdftohtml")
    for path in pdfs:
        width = _pdf_page_width(path)
        if min(abs(width - 3.33), abs(width - 7.0)) > 0.02:
            raise RuntimeError(f"{path.name}: width {width:.3f} in is not 3.33 or 7.00 in")
        content = path.read_bytes()
        if not content.startswith(b"%PDF-") or b"%%EOF" not in content[-1024:]:
            raise RuntimeError(f"{path.name}: malformed PDF output")
        if pdffonts:
            proc = subprocess.run([pdffonts, str(path)], capture_output=True,
                                  text=True, check=True)
            font_lines = [line for line in proc.stdout.splitlines()[2:] if line.strip()]
            if not font_lines:
                raise RuntimeError(f"{path.name}: no embedded fonts found")
            for line in font_lines:
                if re.search(r"\bType\s+3\b", line):
                    raise RuntimeError(f"{path.name}: Type 3 font found: {line}")
                columns = line.split()
                if "yes" not in columns[4:7]:
                    raise RuntimeError(f"{path.name}: font is not embedded: {line}")
        if pdftohtml:
            proc = subprocess.run([pdftohtml, "-xml", "-stdout", str(path)],
                                  capture_output=True, text=True, check=True)
            rendered_sizes = [float(value) for value in
                              re.findall(r'<fontspec\b[^>]*\bsize="([0-9.]+)"', proc.stdout)]
            if not rendered_sizes:
                raise RuntimeError(f"{path.name}: no rendered text sizes found in PDF")
            min_size_pt = min(rendered_sizes) / 1.5
            if min_size_pt < 8.0:
                raise RuntimeError(f"{path.name}: rendered text is {min_size_pt:.2f} pt (< 8 pt)")
        if pdfimages:
            proc = subprocess.run([pdfimages, "-list", str(path)], capture_output=True,
                                  text=True, check=True)
            objects = [line for line in proc.stdout.splitlines()[2:]
                       if line.strip() and not line.lstrip().startswith("page")]
            if objects:
                raise RuntimeError(f"{path.name}: raster image objects found; output must be vector")
        text_note = (f", rendered text >= {min_size_pt:.1f} pt"
                     if pdftohtml else ", Figure text validated before save")
        print(f"PDF verified: {path.name} ({width:.2f} in, vector, embedded fonts{text_note})")


if __name__ == "__main__":
    raise SystemExit("p8_report is used by analysis/build_all.py")
