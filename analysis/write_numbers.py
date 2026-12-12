#!/usr/bin/env python3
"""Generate paper macros from campaign-selected run rows and E1/E2 products."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

from _common import (EXPECTED_REPS, ROOT_DIR, DataHygieneError, counts_value,
                     derived_value, extra, load_campaign, load_csv, load_runs,
                     e9_bias_statistics, manager_budget_info, outcome_value,
                     selected_trace_summary, speedup_point, speedup_stats,
                     timing_metadata_note)
from fig_e1_e2_why import e1_per_rep
from fig_e3_e4_scale import weak_efficiency
from tab_workloads_fill import MODES, SCENARIOS, workload_samples


REQUIRED_MACROS = (
    "cpuModel", "numCores", "maxThreads", "compilerFlags", "numSatL", "numGsL",
    "speedupL", "speedupM", "speedupCentralL", "gainOverCentralL", "effMaxL",
    "strictBoundM", "strictBoundL", "mergedShareM", "imbalanceStaticM", "naiveBias",
    "eventsPerWindowM", "serialEventRate", "traceInputsComplete",
)
ADDITIONAL_SPEEDUPS = ("speedupLMem", "speedupMMem", "speedupCentralLMem",
                       "speedupOneThreadM", "speedupOneThreadMMem")
WEAK_EFFICIENCIES = ("weakEffDirect", "weakEffMemory")
REPETITION_MACROS = (*ADDITIONAL_SPEEDUPS, *WEAK_EFFICIENCIES, "eventsPerWindowHalfEffSpeedup")
WORKLOAD_MACROS = tuple(f"eventsPerWindow{size}{mode}" for size in SCENARIOS for mode in MODES)
MICIUS_MACROS = ("miciusRateHz", "miciusPairs", "miciusQberPct", "miciusSimTime",
                 "miciusExtraLossDb", "miciusTzero", "miciusMinElevDeg")
SEQUENCE_MACROS = ("sequenceRingSpeedup", "sequenceMaxProcs", "sequenceRingEvents",
                   "sequenceRingEventRate")
EXTRA_MACROS = (*SEQUENCE_MACROS, 
    "centralSaturationThreads", "centralManagerWaitPct", "staticBarrierWaitPct",
    "orderfreeLockWaitPct", "eventsPerWindowHalfEffThreshold", "naiveBiasCI", "naiveBiasN",
    "naiveBiasRace", "naiveBiasRaceCI", "deferredBiasM", "deferredBiasMCI",
    "deferredBiasRace", "deferredBiasRaceCI", "naiveOffsetM", "naiveOffsetMCI",
    "speedupLMin", "speedupLMax", "speedupMMin", "speedupMMax",
    "speedupCentralLMin", "speedupCentralLMax", "gainOverCentralLMin",
    "gainOverCentralLMax",
    *MICIUS_MACROS, *WORKLOAD_MACROS,
    *(name + suffix for name in REPETITION_MACROS for suffix in ("", "Min", "Max")),
)


def median(values: list[float]) -> float | None:
    return float(np.median(values)) if values else None


def scaling_threads(max_threads: int) -> list[int]:
    values = []
    thread_count = 1
    while thread_count <= max_threads:
        values.append(thread_count)
        thread_count *= 2
    return sorted(set(values + ([max_threads] if max_threads else [])))


def escaped_text(value: str) -> str:
    result = value.replace("\\", r"\textbackslash{}").replace("_", r"\_")
    result = result.replace("%", r"\%").replace("#", r"\#").replace("&", r"\&")
    result = result.replace("{", r"\{").replace("}", r"\}")
    return result


def _metadata(rows: list[dict]) -> tuple[dict, bool]:
    timing_rows = [row for row in rows if row.get("_experiment") == "E3"]
    if not timing_rows:
        print("warning: no selected E3 timing row for machine metadata", file=sys.stderr)
        return {}, True
    identities = {(r.get("hostname"), r.get("git_hash"), r.get("compiler"),
                   r.get("compiler_flags")) for r in timing_rows}
    if len(identities) != 1 or any(value in (None, "") for value in next(iter(identities))):
        print("warning: selected E3 machine/build metadata is incomplete or mixed", file=sys.stderr)
        return {}, True
    try:
        cores = {int(extra(row)["physical_cores"]) for row in timing_rows
                 if extra(row).get("physical_cores") is not None}
        cpu = {str(extra(row)["cpu_model"]) for row in timing_rows if extra(row).get("cpu_model")}
        flags = {str(row["compiler_flags"]) for row in timing_rows if row.get("compiler_flags")}
        if len(cores) != 1 or len(cpu) != 1 or len(flags) != 1:
            return {}, True
        return {"numCores": float(next(iter(cores))),
                "maxThreads": float(next(iter(cores))),
                "cpuModel": escaped_text(next(iter(cpu))),
                "compilerFlags": " ".join(r"\texttt{" + escaped_text(flag) + "}"
                                          for flag in next(iter(flags)).split())}, False
    except (KeyError, TypeError, ValueError):
        return {}, True


def _metadata_macro_values(rows: list[dict], metadata: dict,
                           bad_cohort: bool) -> dict[str, tuple[object, bool]]:
    result = {name: (metadata.get(name), bad_cohort) for name in
              ("cpuModel", "numCores", "maxThreads", "compilerFlags")}
    l_rows = [row for row in rows if row.get("_experiment") == "E1"
              and row.get("config_name") == "L_direct"]
    if len(l_rows) == 1:
        sat = extra(l_rows[0]).get("num_satellites")
        stations = extra(l_rows[0]).get("num_stations")
    else:
        sat = stations = None
    result["numSatL"] = (float(sat) if sat is not None else None, sat is None)
    result["numGsL"] = (float(stations) if stations is not None else None, stations is None)
    return result


def _trace_data(results: Path) -> tuple[dict, dict]:
    summaries = {}
    manifests = {}
    for scenario in ("C144", "C528", "C1584"):
        for mode in ("direct", "memory"):
            name = f"E1_{scenario}_{mode}_summary.json"
            summary, manifest = selected_trace_summary(results, "E1", name)
            summaries[f"E1_{scenario}_{mode}"] = summary
            manifests[f"E1_{scenario}_{mode}"] = manifest
    summary, manifest = selected_trace_summary(results, "E2", "E2_M_long_summary.json")
    summaries["E2"] = summary
    manifests["E2"] = manifest
    return summaries, manifests


def _trace_complete(summaries: dict, manifests: dict,
                    result_root: Path) -> tuple[bool, bool]:
    known = True
    complete = True
    for key, summary in summaries.items():
        if summary is None or manifests.get(key) is None:
            known = False
            complete = False
        elif summary.get("trace_complete") is not True:
            complete = False
        if key.startswith("E1_"):
            # Product names are fixed by the experiment schema; a selected
            # summary is insufficient if its matching compact CSV is absent.
            scenario_mode = key.removeprefix("E1_")
            product = result_root / "analysis" / f"E1_{scenario_mode}.csv"
            if not product.is_file() or product.stat().st_size == 0:
                known = False
                complete = False
        elif key == "E2":
            for name in ("E2_M_long_heatmap.csv.gz", "E2_imbalance.csv"):
                product = result_root / "analysis" / name
                if not product.is_file() or product.stat().st_size == 0:
                    known = False
                    complete = False
    return complete, known


def _strict_bound(rows: list[dict], result_root: Path, scenario: str,
                  mode: str = "memory") -> tuple[float | None, bool]:
    stem = f"E1_{scenario}_{mode}_summary.json"
    summary, manifest = selected_trace_summary(result_root, "E1", stem)
    csv_path = result_root / "analysis" / f"E1_{scenario}_{mode}.csv"
    if summary is None or manifest is None or summary.get("trace_complete") is not True:
        return None, True
    products = load_csv(csv_path)
    try:
        expected = int(summary["expected_bins_or_windows"])
    except (KeyError, TypeError, ValueError):
        return None, True
    expected -= int(any(str(row.get("partial", "0")) == "1" for row in products))
    per_rep = e1_per_rep(products, expected)
    if len(per_rep) != 1:
        return None, True
    return next(iter(per_rep.values()))[0], False


def _merged_share(result_root: Path) -> tuple[float | None, bool]:
    stem = "E1_C528_memory_summary.json"
    summary, manifest = selected_trace_summary(result_root, "E1", stem)
    if summary is None or manifest is None or summary.get("trace_complete") is not True:
        return None, True
    try:
        expected = int(summary["expected_bins_or_windows"])
    except (KeyError, TypeError, ValueError):
        return None, True
    products = load_csv(result_root / "analysis" / "E1_C528_memory.csv")
    expected -= int(any(str(row.get("partial", "0")) == "1" for row in products))
    per_rep = e1_per_rep(products, expected)
    if len(per_rep) != 1:
        return None, True
    return 100.0 * next(iter(per_rep.values()))[1], False


def _manager_workers(rows: list[dict], experiment: str, store: str,
                     core_budget: int) -> int | None:
    info = manager_budget_info(rows, experiment, store, core_budget)
    for issue in info["issues"]:
        print(f"warning: {issue}", file=sys.stderr)
    return info["max_workers"]


def _required_speedup(rows: list[dict], experiment: str, config: str,
                      mode: str, store: str,
                      threads: int | None) -> tuple[float | None, bool, dict]:
    if threads is None:
        return None, True, {"samples": {}, "partial": True,
                            "reason": "manager worker count unavailable from selected rows"}
    point = speedup_point(rows, experiment=experiment, config_name=config, mode=mode,
                          store=store, sched="dynamic", threads=threads)
    stats = speedup_stats(point)
    incomplete = point.get("partial", True) or set(point.get("samples", {})) != EXPECTED_REPS
    return (stats["estimate"] if not incomplete else None, incomplete, point)


def _trace_imbalance(results: Path) -> tuple[float | None, bool]:
    summary, manifest = selected_trace_summary(results, "E2", "E2_M_long_summary.json")
    if summary is None or manifest is None or summary.get("trace_complete") is not True:
        return None, True
    rows = load_csv(results / "analysis" / "E2_imbalance.csv")
    if not rows:
        return None, True
    threads = max((int(row["thread_count"]) for row in rows if row.get("thread_count")),
                  default=0)
    values = [float(row["max_mean"]) for row in rows
              if int(row.get("thread_count", 0)) == threads
              and row.get("placement") == "static-oracle"
              and float(row.get("events", 0)) > 0]
    return (median(values), False) if values else (None, True)


def _naive_bias(rows: list[dict], max_threads: int,
                statistics: dict | None = None) -> tuple[float | None, float | None,
                                                        float | None, bool]:
    statistics = statistics or e9_bias_statistics(rows, max_threads, emit_warnings=False)
    item = statistics[("M_memory", 50, "race_naive")]
    return item["mean"], item["ci"], float(item["n"]), item["partial"]


def _phase_percent(rows: list[dict], *, store: str, schedulers: set[str],
                    phase: str, core_budget: int, combine: bool = False) -> tuple[float | None, bool]:
    selected = [row for row in rows if row.get("_experiment") == "E5"
                and str(row.get("config_name", "")).startswith("L_")
                and row.get("mode") == "direct" and row.get("engine") == "parallel"
                and row.get("store") == store and row.get("sched") in schedulers]
    selected_at_budget = []
    for row in selected:
        manager_n = extra(row).get("manager_threads")
        source = row.get("_source", "<row>")
        if manager_n is None:
            print(f"warning: E5 {store}: manager_threads missing at {source}", file=sys.stderr)
            return None, True
        try:
            workers = int(row["threads"])
            managers = int(manager_n)
        except (KeyError, TypeError, ValueError) as exc:
            raise DataHygieneError(f"invalid E5 thread budget at {source}") from exc
        if workers < 1 or managers < 0:
            raise DataHygieneError(f"invalid E5 thread budget at {source}")
        if workers + managers == core_budget:
            selected_at_budget.append(row)
    selected = selected_at_budget
    by_rep: dict[int, list[float]] = defaultdict(list)
    sched_rep = set()
    for row in selected:
        try:
            phases = row["phase_s"]
            total = sum(float(phases[key]) for key in
                        ("event", "lock", "barrier", "drain", "observe", "sched"))
            if total <= 0:
                continue
            by_rep[int(extra(row)["rep"])].append(100.0 * float(phases[phase]) / total)
            sched_rep.add((row.get("sched"), int(extra(row)["rep"])))
        except (KeyError, TypeError, ValueError):
            continue
    if set(by_rep) != EXPECTED_REPS:
        return None, True
    if combine:
        if any(not all((sched, rep) in sched_rep for sched in schedulers)
               for rep in EXPECTED_REPS):
            return None, True
        values = [float(np.mean(by_rep[rep])) for rep in sorted(EXPECTED_REPS)]
    else:
        if any(len(by_rep[rep]) != 1 for rep in EXPECTED_REPS):
            return None, True
        values = [by_rep[rep][0] for rep in sorted(EXPECTED_REPS)]
    return float(np.median(values)), False


def _e7_threshold(rows: list[dict], max_threads: int) -> tuple[float | None, dict]:
    serial_rows = [row for row in rows if row.get("_experiment") == "E7"
                   and row.get("engine") == "serial"]
    configs = sorted({str(row.get("config_name")) for row in serial_rows})
    points = []
    for config in configs:
        serial_config = [row for row in serial_rows if row.get("config_name") == config]
        window_values = {float(derived_value(row, "events_per_window")) for row in serial_config
                         if derived_value(row, "events_per_window") is not None}
        if len(window_values) != 1:
            return None, {}
        value, incomplete, point = _required_speedup(
            rows, "E7", config, "direct", "orderfree", max_threads)
        if incomplete or value is None:
            return None, {}
        points.append((next(iter(window_values)), value / max_threads, point))
    if len(points) != 7:
        return None, {}
    points.sort(key=lambda point: point[0])
    for index, (work, _, samples) in enumerate(points):
        if all(efficiency > 0.5 for _, efficiency, _ in points[index:]):
            return work, samples
    return None, {}


def _repetition_macros(name: str, point: dict, partial: bool = False) -> dict:
    stats = speedup_stats(point)
    incomplete = partial or point.get("samples", {}).keys() != EXPECTED_REPS
    return {name + suffix: (stats[stat], incomplete)
            for suffix, stat in (("", "estimate"), ("Min", "min"), ("Max", "max"))}


def _sequence_values(rows: list[dict]) -> dict[str, tuple[object, bool]]:
    """Parallel SeQUeNCe ring example (E0): self-relative speedup at the most MPI processes."""
    ring = [row for row in rows if row.get("_experiment") == "E0"
            and str(extra(row).get("topology", row.get("config_name", ""))).startswith("ring")]
    walls: dict[int, list[float]] = defaultdict(list)
    events: set[int] = set()
    for row in ring:
        walls[int(row["threads"])].append(float(row["wall_s"]))
        if isinstance(row.get("events"), int):
            events.add(row["events"])
    values: dict[str, object] = {}
    if 1 in walls and len(walls) > 1:
        top = max(walls)
        base = float(np.mean(walls[1]))
        values = {"sequenceRingSpeedup": base / float(np.mean(walls[top])),
                  "sequenceMaxProcs": top,
                  "sequenceRingEventRate": f"{min(events) / base:,.0f}".replace(",", "{,}")
                  if events else None,
                  "sequenceRingEvents": f"{min(events):,.0f}".replace(",", "{,}") if events else None}
        values = {k: v for k, v in values.items() if v is not None}
    return {name: (values.get(name), name not in values) for name in SEQUENCE_MACROS}


def _micius_values(rows: list[dict]) -> dict[str, tuple[object, bool]]:
    config = json.loads((ROOT_DIR / "configs" / "micius.json").read_text(encoding="utf-8"))
    values = {
        "miciusExtraLossDb": config["channel"]["extra_loss_db"],
        "miciusTzero": config["channel"]["t0"],
        "miciusMinElevDeg": config["contact"]["min_elev_deg"],
    }
    selected = [row for row in rows if row.get("_experiment") == "MICIUS"
                and row.get("config_name") == "micius"
                and row.get("engine") == "serial" and row.get("mode") == config["mode"]
                and row.get("sim_time_s") == config["sim_time_s"]]
    if len(selected) == 1:
        row = selected[0]
        pairs = (counts_value(row) or {}).get("pairs_created")
        sim_time = row["sim_time_s"]
        qber = outcome_value(row, "qber")
        values.update(miciusSimTime=sim_time)
        if type(pairs) is int and pairs >= 0:
            values.update(miciusPairs=pairs, miciusRateHz=pairs / sim_time)
        if isinstance(qber, (int, float)) and 0 <= qber <= 1:
            values.update(miciusQberPct=100 * qber)
    return {name: (values.get(name), name not in values) for name in MICIUS_MACROS}


def build_values(rows: list[dict], result_root: Path) -> dict[str, tuple[object, bool]]:
    campaign = load_campaign(result_root)
    core_budget = int(campaign.get("physical_cores", 0))
    e3 = [row for row in rows if row.get("_experiment") == "E3"]
    metadata, bad_metadata = _metadata(rows)
    meta_values = _metadata_macro_values(rows, metadata, bad_metadata)
    summaries, manifests = _trace_data(result_root)
    traces_complete, traces_known = _trace_complete(summaries, manifests, result_root)

    orderfree_workers = _manager_workers(e3, "E3", "orderfree", core_budget)
    central_workers = _manager_workers(e3, "E3", "central", core_budget)
    speed_l, speed_l_partial, point_l = _required_speedup(
        e3, "E3", "L_direct", "direct", "orderfree", orderfree_workers)
    speed_m, speed_m_partial, point_m = _required_speedup(
        e3, "E3", "M_direct", "direct", "orderfree", orderfree_workers)
    speed_central, central_partial, point_central = _required_speedup(
        e3, "E3", "L_direct", "direct", "central", central_workers)
    speed_l_stats = speedup_stats(point_l)
    speed_m_stats = speedup_stats(point_m)
    central_stats = speedup_stats(point_central)
    gain = None
    gain_min = gain_max = None
    gain_samples = []
    gain_partial = speed_l_partial or central_partial
    common_reps = set(point_l.get("samples", {})) & set(point_central.get("samples", {}))
    if common_reps == EXPECTED_REPS and not gain_partial:
        gain_samples = [point_l["samples"][rep] / point_central["samples"][rep]
                        for rep in sorted(EXPECTED_REPS)]
        gain = point_central["parallel_mean"] / point_l["parallel_mean"]
        gain_min, gain_max = min(gain_samples), max(gain_samples)
    else:
        gain_partial = True

    strict_m, strict_m_partial = _strict_bound(rows, result_root, "C528")
    strict_l, strict_l_partial = _strict_bound(rows, result_root, "C1584")
    merged, merged_partial = _merged_share(result_root)
    imbalance, imbalance_partial = _trace_imbalance(result_root)
    e9_stats = e9_bias_statistics(rows, core_budget, emit_warnings=False)
    naive_race = e9_stats[("micro_race", 50, "race_naive")]
    deferred_m = e9_stats[("M_memory", 50, "race_deferred")]
    deferred_race = e9_stats[("micro_race", 50, "race_deferred")]
    naive_offset_m = e9_stats[("M_memory", 50, "offset_parallel")]
    naive_mean, naive_ci, naive_n, naive_partial = _naive_bias(rows, core_budget, e9_stats)

    m_serial = [row for row in e3 if row.get("engine") == "serial"
                and row.get("config_name") == "M_direct"]
    serial_rate = None
    if len(m_serial) == 5:
        walls = [float(row["wall_s"]) for row in m_serial]
        event_counts = {int(row["events"]) for row in m_serial}
        if len(event_counts) == 1 and all(wall > 0 for wall in walls):
            serial_rate = next(iter(event_counts)) / float(np.mean(walls))

    central_scaling = {}
    saturation_partial = False
    for workers in scaling_threads(central_workers) if central_workers is not None else []:
        value, partial, _point = _required_speedup(
            e3, "E3", "L_direct", "direct", "central", workers)
        central_scaling[workers] = value
        saturation_partial |= partial
    saturation = None
    thread_steps = sorted(central_scaling)
    for left, right in zip(thread_steps, thread_steps[1:]):
        a, b = central_scaling[left], central_scaling[right]
        if a is not None and b is not None and a > 0 and b / a - 1.0 < 0.10:
            saturation = float(left)
            break
    if central_workers is None or len(central_scaling) != len(scaling_threads(central_workers)):
        saturation_partial = True

    central_wait, central_wait_partial = _phase_percent(
        rows, store="central", schedulers={"dynamic"}, phase="lock", core_budget=core_budget)
    static_barrier, static_barrier_partial = _phase_percent(
        rows, store="orderfree", schedulers={"static-geo", "static-sa", "static-oracle"},
        phase="barrier", core_budget=core_budget, combine=True)
    orderfree_lock, orderfree_lock_partial = _phase_percent(
        rows, store="orderfree", schedulers={"dynamic"}, phase="lock", core_budget=core_budget)
    threshold, threshold_samples = _e7_threshold(rows, core_budget)

    additional_macros = {}
    for name, config, mode, store, workers in (
        ("speedupLMem", "L_memory", "memory", "orderfree", orderfree_workers),
        ("speedupMMem", "M_memory", "memory", "orderfree", orderfree_workers),
        ("speedupCentralLMem", "L_memory", "memory", "central", central_workers),
        ("speedupOneThreadM", "M_direct", "direct", "orderfree", 1),
        ("speedupOneThreadMMem", "M_memory", "memory", "orderfree", 1),
    ):
        _, partial, point = _required_speedup(e3, "E3", config, mode, store, workers)
        additional_macros.update(_repetition_macros(name, point, partial))
    weak, _ = weak_efficiency([row for row in rows if row.get("_experiment") == "E4"])
    for mode, name in zip(MODES, WEAK_EFFICIENCIES):
        samples = weak.get((mode, core_budget), [])
        by_rep = dict(samples)
        additional_macros.update(_repetition_macros(name, {"samples": by_rep}, len(by_rep) != len(samples)))
    additional_macros.update(_repetition_macros("eventsPerWindowHalfEffSpeedup", threshold_samples))

    workload = workload_samples(rows, warn=False)
    _, events_window = workload[("C528", "direct")]
    for size, scenario in SCENARIOS.items():
        for mode in MODES:
            _, windows = workload[(scenario, mode)]
            formatted = None if windows is None else f"{windows:,.0f}".replace(",", "{,}")
            additional_macros[f"eventsPerWindow{size}{mode}"] = (formatted, windows is None)

    return {
        **meta_values,
        **_micius_values(rows),
        **_sequence_values(rows),
        **additional_macros,
        "speedupL": (speed_l, speed_l_partial),
        "speedupM": (speed_m, speed_m_partial),
        "speedupCentralL": (speed_central, central_partial),
        "gainOverCentralL": (gain, gain_partial),
        "speedupLMin": (speed_l_stats["min"], speed_l_partial),
        "speedupLMax": (speed_l_stats["max"], speed_l_partial),
        "speedupMMin": (speed_m_stats["min"], speed_m_partial),
        "speedupMMax": (speed_m_stats["max"], speed_m_partial),
        "speedupCentralLMin": (central_stats["min"], central_partial),
        "speedupCentralLMax": (central_stats["max"], central_partial),
        "gainOverCentralLMin": (gain_min, gain_partial),
        "gainOverCentralLMax": (gain_max, gain_partial),
        "effMaxL": (speed_l / core_budget if speed_l is not None and core_budget else None,
                    speed_l_partial),
        "strictBoundM": (strict_m, strict_m_partial),
        "strictBoundL": (strict_l, strict_l_partial),
        "mergedShareM": (merged, merged_partial),
        "imbalanceStaticM": (imbalance, imbalance_partial),
        "naiveBias": (naive_mean, naive_partial),
        "naiveBiasCI": (naive_ci, naive_partial or naive_ci is None),
        "naiveBiasN": (naive_n, naive_partial),
        "naiveBiasRace": (naive_race["mean"], naive_race["partial"]),
        "naiveBiasRaceCI": (naive_race["ci"], naive_race["partial"] or naive_race["ci"] is None),
        "deferredBiasM": (deferred_m["mean"], deferred_m["partial"]),
        "deferredBiasMCI": (deferred_m["ci"], deferred_m["partial"] or deferred_m["ci"] is None),
        "deferredBiasRace": (deferred_race["mean"], deferred_race["partial"]),
        "deferredBiasRaceCI": (deferred_race["ci"], deferred_race["partial"] or deferred_race["ci"] is None),
        "naiveOffsetM": (naive_offset_m["mean"], naive_offset_m["partial"]),
        "naiveOffsetMCI": (naive_offset_m["ci"], naive_offset_m["partial"] or naive_offset_m["ci"] is None),
        "eventsPerWindowM": (events_window, events_window is None),
        "serialEventRate": (serial_rate, serial_rate is None),
        "traceInputsComplete": ("yes" if traces_complete else "no", not traces_known),
        "centralSaturationThreads": (saturation, saturation_partial or not central_scaling),
        "centralManagerWaitPct": (central_wait, central_wait_partial),
        "staticBarrierWaitPct": (static_barrier, static_barrier_partial),
        "orderfreeLockWaitPct": (orderfree_lock, orderfree_lock_partial),
        "eventsPerWindowHalfEffThreshold": (threshold, threshold is None),
    }


def macro_value(name: str, value, digits: int, incomplete: bool) -> str:
    if incomplete or value is None:
        print(f"warning: incomplete inputs for \\{name}; writing \\PH{{TBD}}", file=sys.stderr)
        return r"\PH{TBD}"
    if isinstance(value, str):
        return value or r"\PH{TBD}"
    if not math.isfinite(float(value)):
        return r"\PH{TBD}"
    return f"{float(value):.{digits}f}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--out", type=Path, default=Path("paper_figs"))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    rows = load_runs(args.results)
    values = build_values(rows, args.results)
    digits = {"strictBoundM": 2, "strictBoundL": 2, "mergedShareM": 1,
              "imbalanceStaticM": 2, "naiveBias": 4, "naiveBiasCI": 4,
              "naiveBiasRace": 4, "naiveBiasRaceCI": 4, "deferredBiasM": 4,
              "deferredBiasMCI": 4, "deferredBiasRace": 4, "deferredBiasRaceCI": 4,
              "naiveOffsetM": 4, "naiveOffsetMCI": 4,
              "naiveBiasN": 0, "eventsPerWindowM": 1,
              "serialEventRate": 1, "centralManagerWaitPct": 1,
              "staticBarrierWaitPct": 1, "orderfreeLockWaitPct": 1,
              "eventsPerWindowHalfEffThreshold": 1, "speedupL": 1, "speedupM": 1,
              "speedupCentralL": 1, "gainOverCentralL": 1, "effMaxL": 1,
              "speedupLMin": 1, "speedupLMax": 1, "speedupMMin": 1,
              "speedupMMax": 1, "speedupCentralLMin": 1,
              "speedupCentralLMax": 1, "gainOverCentralLMin": 1,
              "gainOverCentralLMax": 1,
              "miciusRateHz": 2, "miciusPairs": 0, "miciusQberPct": 1,
              "miciusSimTime": 0, "miciusMinElevDeg": 1,
              "numCores": 0, "maxThreads": 0, "numSatL": 0, "numGsL": 0,
              "centralSaturationThreads": 0,
              "sequenceRingSpeedup": 1, "sequenceMaxProcs": 0}
    for name in (*ADDITIONAL_SPEEDUPS, "eventsPerWindowHalfEffSpeedup"):
        digits.update({name + suffix: 1 for suffix in ("", "Min", "Max")})
    macros = REQUIRED_MACROS + EXTRA_MACROS
    campaign = load_campaign(args.results)
    lines = ["% Generated by analysis/write_numbers.py from the selected campaign rows/products.",
             f"% Campaign: {campaign.get('label', 'unspecified')}.",
             "% Fixed-workload speedup is mean Serial wall time / mean parallel wall time.",
             r"% Direct mode: \speedupL, \speedupM, \effMaxL, and \gainOverCentralL.",
             f"% {timing_metadata_note(rows, 'E3')}"]
    for name in macros:
        value, incomplete = values.get(name, (None, True))
        formatted = macro_value(name, value, digits.get(name, 2), bool(incomplete))
        lines.append(f"\\newcommand{{\\{name}}}{{{formatted}}}")
    (args.out / "numbers.tex").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("numbers.tex macros:", ", ".join(macros))


if __name__ == "__main__":
    main()
