#!/usr/bin/env python3
"""Create deterministic schema-shaped E1--E9 data outside results/raw."""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import math
import re
import statistics
from collections import defaultdict
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HOST = "synthetic"
def thread_scales(max_threads: int) -> tuple[int, ...]:
    values = []
    n = 1
    while n <= max_threads:
        values.append(n)
        n *= 2
    return tuple(sorted(set(values + [max_threads])))


# The synthetic fixture exercises the repository's gpu4 experiment grid, even
# when the test process runs on a smaller workstation.
CORES = 16
THREADS = thread_scales(CORES)
E2_THREADS = tuple(sorted({min(4, CORES), min(8, CORES), CORES}))
FLAGS = "-O3 -DNDEBUG -Wall -Wextra -Wpedantic -ffp-contract=off -march=native -std=c++20"
BASE_WALL = {
    "S_direct": 0.25, "S_memory": 0.45,
    "M_direct": 2.0, "M_memory": 4.0,
    "L_direct": 15.0, "L_memory": 25.0,
    "micro_race": 0.02,
}
RATES = (10_000_000, 30_000_000, 100_000_000, 300_000_000,
         1_000_000_000, 3_000_000_000, 10_000_000_000)
CUTOFFS = (10, 20, 50, 100, 200)
STORES = ("orderfree", "central", "sharded", "globallock")
SCHEDS = ("static-geo", "static-sa", "static-oracle", "dynamic", "dynamic-claim")


def fnv1a64(text: str) -> str:
    value = 14695981039346656037
    for byte in text.encode("utf-8"):
        value ^= byte
        value = (value * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return f"{value:016x}"


def stable_hash(name: str, mode: str, cutoff: int | None = None) -> str:
    payload = json.dumps({"config_name": name, "mode": mode, "cutoff_ms": cutoff},
                         sort_keys=True, separators=(",", ":"))
    return fnv1a64(payload)


def scenario_base(config_name: str, mode: str) -> str:
    if config_name.startswith("E9_micro_race"):
        return "micro_race"
    if config_name.startswith("E9_M_memory"):
        return "M_memory"
    if config_name.startswith("E7_"):
        return "M_direct"
    if config_name.startswith("W"):
        return "M_" + mode
    if config_name == "M_long":
        return "M_direct"
    return config_name


def scenario_counts(base: str, seed: int, cutoff: int | None = None) -> dict:
    events0 = {"S_direct": 8_000_000, "S_memory": 9_000_000,
               "M_direct": 30_000_000, "M_memory": 33_000_000,
               "L_direct": 100_000_000, "L_memory": 110_000_000,
               "micro_race": 80_000}[base]
    if base == "micro_race":
        events0 = 800_000
    if cutoff is not None:
        events0 = int(events0 * (0.85 + cutoff / 1000.0))
    events = events0 + seed * 101
    pairs = max(1, events // 30)
    arrivals = pairs * 2
    measured = max(1, pairs - seed * 3)
    delivered = max(1, pairs // 3)
    return {
        "events_by_type": {"PhotonArrival": arrivals, "PairEmission": pairs,
                           "StationMeasure": measured},
        "pairs_created": pairs,
        "arrivals": arrivals,
        "measured": measured,
        "stored": max(0, pairs - measured),
        "discards_no_memory": seed % 7,
        "discards_cutoff": seed % 11 if cutoff else 0,
        "discards_swap_failed": seed % 5,
        "swaps_attempted": delivered + seed % 3,
        "swaps_succeeded": delivered,
        "delivered_halves": delivered * 2,
        "delivered_pairs": delivered,
        "delivered_both": delivered,
        "finalized_pairs": delivered,
        "sifted_bits": max(1, measured // 2),
        "naive_reads": delivered if cutoff else 0,
    }


def paper_counts(config_name: str) -> tuple[int, int]:
    if config_name.startswith("S_"):
        return 144, 20
    if config_name.startswith("L_"):
        return 1584, 120
    if config_name.startswith("W"):
        match = re.match(r"W(\d+)_", config_name)
        scale = int(match.group(1)) / CORES if match else 1
        return max(1, round(528 * scale)), max(4, round(60 * scale))
    if "micro_race" in config_name:
        return 1, 3
    return 528, 60


def qber_for(seed: int, variant: str, mode: str) -> float:
    variant_nudge = {"serial/serial/none/deferred": 0.0,
                     "parallel/orderfree/dynamic/deferred": 0.0002}.get(variant, 0.0004)
    return min(0.49, 0.018 + (seed % 11) * 0.0007 + variant_nudge)


def fidelity_for(seed: int, mode: str, obs: str, variant: str,
                 cutoff: int | None, base_name: str) -> tuple[float, float]:
    base = 0.91 + (seed % 9) * 0.001 - (cutoff or 50) * 0.00008
    is_parallel = variant.startswith("parallel/")
    deferred = base + (((seed % 5) - 2) * 0.000025 if is_parallel else 0.0)
    naive = base
    if obs == "naive" and is_parallel:
        naive += 0.065 * math.exp(-(cutoff or 50) / 66.0)
        if "micro_race" in base_name:
            naive += 0.01
    return (max(0.25, min(0.9999, deferred)),
            max(0.25, min(0.9999, naive)))


def speedup(store: str, threads: int, config_name: str, mode: str) -> float:
    if threads <= 1:
        return {"orderfree": 0.94, "central": 0.75,
                "sharded": 0.80, "globallock": 0.63}[store]
    if store == "orderfree":
        if config_name == "L_direct" and threads == CORES:
            return 10.0
        if config_name == "M_direct" and threads == CORES:
            return 7.5
        return min(0.95 * threads, threads * (0.70 + 0.04 * math.log2(threads)))
    if store == "central":
        return min(0.75 * threads, 3.0)
    if store == "sharded":
        return min(0.72 * threads, 7.8)
    return min(0.58 * threads, 5.9)


def phase_times(wall_s: float, threads: int, store: str, sched: str) -> dict:
    fractions = {"event": 0.69, "lock": 0.03, "barrier": 0.12,
                 "drain": 0.06, "observe": 0.05, "sched": 0.05}
    if store == "central":
        fractions.update(event=0.43, lock=0.34, barrier=0.10, drain=0.04, observe=0.04, sched=0.05)
    if sched in {"static-geo", "static-sa", "static-oracle"}:
        fractions["barrier"] += 0.08
        fractions["event"] -= 0.08
    scale = wall_s * max(1, threads)
    return {key: scale * value for key, value in fractions.items()}


def make_row(*, experiment: str, config_name: str, mode: str,
             engine: str, store: str, sched: str, obs: str, threads: int,
             seed: int, rep: int, wall_s: float, events: int,
             lookahead_ns: int = 10_000_000, sim_time_s: float = 60.0,
             source_rate_hz: float = 1e9, cutoff: int | None = None,
             phase_store: str | None = None,
             manager_threads: int | None = None,
             num_satellites: int | None = None, num_stations: int | None = None,
             events_window: float | None = None) -> dict:
    variant = f"{engine}/{store}/{sched}/{obs}"
    base = scenario_base(config_name, mode)
    counts = scenario_counts(base, seed, cutoff)
    qber = qber_for(seed, variant, mode)
    f_def, f_naive = fidelity_for(seed, mode, obs, variant, cutoff, base)
    if events_window is None:
        events_window = events * lookahead_ns / (sim_time_s * 1e9)
    config_hash = stable_hash(config_name, mode, cutoff)
    if manager_threads is None:
        manager_threads = ((1 if store == "central" else 4 if store == "sharded" else 0)
                           if engine == "parallel" else 0)
    sat_count, gs_count = paper_counts(config_name)
    return {
        "schema": 1,
        "timestamp": "2026-11-15T00:00:00Z",
        "git_hash": "synthetic-p78-0000000",
        "git_dirty": False,
        "hostname": HOST,
        "compiler": "GNU 13.3.0",
        "compiler_flags": FLAGS,
        "build_type": "Release",
        "tsan": False,
        "config_name": config_name,
        "config_hash": config_hash,
        "config_file": f"configs/generated/{config_name}.json",
        "mode": mode,
        "engine": engine,
        "store": store,
        "sched": sched,
        "obs": obs,
        "threads": threads,
        "pinned": True,
        "seed": seed,
        "sim_time_s": sim_time_s,
        "wall_s": wall_s,
        "setup_s": 0.01,
        "events": events,
        "windows": 0 if engine == "serial" else max(1, int(sim_time_s * 1000 / (lookahead_ns / 1e6))),
        "lookahead_ns": lookahead_ns,
        "phase_s": phase_times(wall_s, threads,
                               phase_store or store, sched) if engine == "parallel" else {
                                   "event": wall_s, "lock": 0.0, "barrier": 0.0,
                                   "drain": 0.0, "observe": 0.0, "sched": 0.0},
        "metrics": {
            "counts": counts,
            "outcomes": {
                "sifted_errors": int(counts["sifted_bits"] * qber),
                "qber": qber,
                "fidelity_deferred_mean": f_def,
                "fidelity_deferred_n": counts["delivered_pairs"],
                "fidelity_naive_mean": f_naive,
                "fidelity_naive_n": counts["naive_reads"],
            },
            "derived": {
                "events_per_window": events_window,
                "events_per_s": events / wall_s if wall_s > 0 else None,
                "live_pairs_end": 0,
                "coincidence_rate_hz": counts["pairs_created"] / sim_time_s,
            },
        },
        "extra": {
            "experiment": experiment,
            "variant": variant,
            "rep": rep,
            "physical_cores": CORES,
            "manager_threads": manager_threads,
            "cpu_model": "Intel Xeon w5-3435X",
            "config_source_sha256": hashlib.sha256(config_name.encode()).hexdigest(),
            "num_satellites": num_satellites or sat_count,
            "num_stations": num_stations or gs_count,
            "source_rate_hz": source_rate_hz,
            "sim_time_s_config": sim_time_s,
            "cutoff_ms": cutoff,
        },
    }


def write_runs(root: Path, experiment: str, rows: list[dict]) -> None:
    path = root / "raw" / experiment.lower() / f"{HOST}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")


def add_run(rows: list[dict], **kwargs) -> None:
    rows.append(make_row(**kwargs))


def generate_e1_e2(root: Path) -> None:
    e1_result_rows = []
    for short in ("S", "M", "L"):
        scenario = {"S": "C144", "M": "C528", "L": "C1584"}[short]
        for mode in ("direct", "memory"):
            config_name = f"{short}_{mode}"
            rows = []
            for rep in (1,):
                bound = {"S": 4.8, "M": 3.2, "L": 2.3}[short]
                if mode == "memory":
                    bound *= 0.9
                for window in range(30):
                    events = 1000 + 3 * window + rep * 7
                    component = max(1, round(events / bound))
                    rows.append({
                        "scenario": scenario, "mode": mode, "rep": rep,
                        "window": window, "start_ns": window * 10_000_000,
                        "window_events": events,
                        "largest_component_id": f"w{window}-c0",
                        "largest_component_lps": max(2, round(8 / bound)),
                        "largest_component_events": component,
                    })
            path = root / "analysis" / f"E1_{scenario}_{mode}.csv"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
            (root / "analysis" / f"E1_{scenario}_{mode}_summary.json").write_text(
                json.dumps({"trace_complete": True, "trace_warnings": [],
                            "expected_bins_or_windows": 30,
                            "observed_bins_or_windows": 30}) + "\n",
                encoding="utf-8")
            base = f"{short}_{mode}"
            events_n = {"S": 8_000_000, "M": 30_000_000, "L": 100_000_000}[short]
            result_row = make_row(experiment="E1", config_name=base, mode=mode,
                                  engine="serial", store="serial", sched="none", obs="deferred",
                                  threads=1, seed=1, rep=1,
                                  wall_s=BASE_WALL[f"{short}_{mode}"], events=events_n,
                                  sim_time_s=10.0 if short == "S" else 60.0)
            e1_result_rows.append(result_row)
            manifest = {"experiment": "E1", "processed_host": HOST,
                        "git_hash": result_row["git_hash"], "trace_complete": True,
                        "result_line": result_row}
            (root / "analysis" / f"E1_{scenario}_{mode}_manifest.json").write_text(
                json.dumps(manifest) + "\n", encoding="utf-8")
    write_runs(root, "E1", e1_result_rows)

    # E2 trace summaries: one deterministic trace, 60 time bins, LP metadata and placements.
    e2_rows = []
    regions = ("Americas", "Europe", "Asia", "Oceania")
    lp_count, bins, reps = 48, 60, 1
    station_lp_count = lp_count // 3
    for rep in range(1, reps + 1):
        totals = [0] * lp_count
        generated = []
        for bin_id in range(bins):
            phase = 2.0 * math.pi * bin_id / bins
            for lp in range(lp_count):
                region_id = lp % len(regions)
                wave = 1.0 + 0.55 * math.sin(phase + region_id * 0.8 + lp * 0.07)
                events = max(1, int(70 * wave + ((lp + rep) % 9)))
                totals[lp] += events
                generated.append((bin_id, lp, events, region_id))
        order = sorted(range(lp_count), key=lambda lp: totals[lp], reverse=True)
        for thread_count in E2_THREADS:
            assigned = [0] * lp_count
            thread_load = [0] * thread_count
            for lp in order:
                thread = min(range(thread_count), key=lambda t: thread_load[t])
                assigned[lp] = thread
                thread_load[thread] += totals[lp]
            for bin_id, lp, events, region_id in generated:
                e2_rows.append({
                    "scenario": "C528", "rep": rep, "thread_count": thread_count,
                    "bin": bin_id, "start_ms": bin_id * 10,
                    "lp": lp, "kind": "ground" if lp < station_lp_count else "satellite",
                    "region": regions[region_id], "index_in_region": lp // 4,
                    "lat_deg": round(-30 + region_id * 20 + lp * 0.1, 4),
                    "lon_deg": round(-120 + region_id * 70 + lp * 0.1, 4),
                    "role": "hub" if lp % 2 == 0 and lp < station_lp_count else
                            ("leaf" if lp < station_lp_count else ""),
                    "events": events, "thread_geo": (lp // 3) % thread_count,
                    "thread_sa": (lp * 7 + rep) % thread_count,
                    "thread_oracle": assigned[lp],
                })
    path = root / "analysis" / "E2_M_long.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(e2_rows[0]))
        writer.writeheader()
        writer.writerows(e2_rows)
    analysis = root / "analysis"
    compact_path = analysis / "E2_M_long_heatmap.csv.gz"
    compact_fields = ("scenario", "rep", "thread_count", "bin", "start_ms",
                      "lp", "region", "events")
    maximum_threads = max(int(row["thread_count"]) for row in e2_rows)
    compact: dict[tuple[int, int, int], tuple[str, int]] = {}
    for row in e2_rows:
        if int(row["thread_count"]) != maximum_threads:
            continue
        key = (int(row["rep"]), int(row["bin"]) // 10, int(row["lp"]))
        region, events = compact.get(key, (row["region"], 0))
        compact[key] = (region, events + int(row["events"]))
    with gzip.open(compact_path, "wt", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=compact_fields, lineterminator="\n")
        writer.writeheader()
        for (rep, bin_id, lp), (region, events) in sorted(compact.items()):
            writer.writerow({"scenario": "C528", "rep": rep,
                             "thread_count": maximum_threads, "bin": bin_id,
                             "start_ms": bin_id * 100, "lp": lp,
                             "region": region, "events": events})

    imbalance_path = analysis / "E2_imbalance.csv"
    imbalance_fields = ("scenario", "rep", "thread_count", "placement", "bin",
                        "start_ms", "events", "max_thread_events", "max_mean")
    loads: dict[tuple[int, int, str, int, int], list[int]] = defaultdict(list)
    for row in e2_rows:
        rep, threads = int(row["rep"]), int(row["thread_count"])
        coarse_bin = int(row["bin"]) // 10
        for placement, column in (("static-geo", "thread_geo"),
                                  ("static-sa", "thread_sa"),
                                  ("static-oracle", "thread_oracle")):
            loads[(rep, threads, placement, coarse_bin, int(row[column]))].append(
                int(row["events"]))
    with imbalance_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=imbalance_fields, lineterminator="\n")
        writer.writeheader()
        keys = sorted({key[:4] for key in loads})
        for rep, threads, placement, bin_id in keys:
            thread_loads = [sum(loads.get((rep, threads, placement, bin_id, thread), []))
                            for thread in range(threads)]
            total = sum(thread_loads)
            maximum = max(thread_loads, default=0)
            writer.writerow({"scenario": "C528", "rep": rep,
                             "thread_count": threads, "placement": placement,
                             "bin": bin_id, "start_ms": bin_id * 100,
                             "events": total, "max_thread_events": maximum,
                             "max_mean": maximum * threads / total if total else 0})

    oracle_path = analysis / "E2_M_long_oracle_load.csv"
    totals: dict[int, int] = defaultdict(int)
    for row in e2_rows:
        if int(row["rep"]) == 1 and int(row["thread_count"]) == min(E2_THREADS):
            totals[int(row["lp"])] += int(row["events"])
    with oracle_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(("lp", "events"))
        for lp in range(lp_count):
            writer.writerow((lp, totals[lp]))
    e2_medians = []
    with imbalance_path.open(encoding="utf-8", newline="") as fh:
        imbalance_products = list(csv.DictReader(fh))
    for threads in E2_THREADS:
        for placement in ("static-geo", "static-sa", "static-oracle"):
            values = [float(row["max_mean"]) for row in imbalance_products
                      if int(row["thread_count"]) == threads and row["placement"] == placement
                      and int(row["events"]) > 0]
            bins_n = len({int(row["bin"]) for row in imbalance_products
                          if int(row["thread_count"]) == threads
                          and row["placement"] == placement})
            e2_medians.append({"threads": threads, "placement": placement,
                               "median_max_mean": statistics.median(values) if values else 0.0,
                               "nonempty_bins": bins_n})
    (analysis / "E2_M_long_summary.json").write_text(
        json.dumps({"synthetic": True, "trace_complete": True, "trace_warnings": [],
                    "expected_bins_or_windows": 6000,
                    "observed_bins_or_windows": 6000,
                    "medians": e2_medians}) + "\n",
        encoding="utf-8")
    path.unlink()
    e2runs = []
    e2_row = make_row(experiment="E2", config_name="M_long", mode="direct",
                      engine="serial", store="serial", sched="none", obs="deferred",
                      threads=1, seed=1, rep=1, wall_s=0.2, events=3_000_000,
                      sim_time_s=600.0, source_rate_hz=1e7)
    e2runs.append(e2_row)
    write_runs(root, "E2", e2runs)
    (analysis / "E2_M_long_manifest.json").write_text(
        json.dumps({"experiment": "E2", "processed_host": HOST,
                    "git_hash": e2_row["git_hash"], "trace_complete": True,
                    "result_line": e2_row}) + "\n", encoding="utf-8")


def generate_e3(root: Path) -> None:
    rows = []
    configs = [(f"{s}_{mode}", mode) for s in "SML" for mode in ("direct", "memory")]
    for config_name, mode in configs:
        base = BASE_WALL[config_name]
        events = scenario_counts(config_name, 1)["pairs_created"] * 3
        sim_time = 10.0 if config_name.startswith("S_") else 15.0 if config_name.startswith("L_") else 60.0
        for rep in range(1, 6):
            add_run(rows, experiment="E3", config_name=config_name, mode=mode,
                    engine="serial", store="serial", sched="none", obs="deferred",
                    threads=1, seed=1, rep=rep, wall_s=base * (1 + rep * 0.005),
                    events=events, sim_time_s=sim_time)
            for store in STORES:
                managers = 1 if store == "central" else 4 if store == "sharded" else 0
                for threads in thread_scales(max(1, CORES - managers)):
                    sp = speedup(store, threads, config_name, mode)
                    add_run(rows, experiment="E3", config_name=config_name, mode=mode,
                            engine="parallel", store=store, sched="dynamic", obs="deferred",
                            threads=threads, seed=1, rep=rep,
                            wall_s=base * (1 + rep * 0.005) / sp, events=events,
                            sim_time_s=sim_time, manager_threads=managers)
    write_runs(root, "E3", rows)


def generate_e4(root: Path) -> None:
    rows = []
    for mode in ("direct", "memory"):
        base_config = f"M_{mode}"
        for threads in THREADS:
            config_name = f"W{threads}_{mode}"
            sat_count, station_count = max(1, round(528 * threads / CORES)), max(4, round(60 * threads / CORES))
            for rep in range(1, 6):
                wall = BASE_WALL[base_config] * (1.0 + 0.025 * math.log2(threads))
                events = int(scenario_counts(base_config, 1)["pairs_created"] * 3 * threads / CORES)
                add_run(rows, experiment="E4", config_name=config_name, mode=mode,
                        engine="parallel", store="orderfree", sched="dynamic", obs="deferred",
                        threads=threads, seed=1, rep=rep, wall_s=wall,
                        events=max(1, events), num_satellites=sat_count,
                        num_stations=station_count)
    write_runs(root, "E4", rows)


def generate_e5(root: Path) -> None:
    rows = []
    for config_name, mode in (("M_direct", "direct"), ("L_direct", "direct")):
        base = BASE_WALL[config_name]
        events = scenario_counts(config_name, 1)["pairs_created"] * 3
        sim_time = 15.0 if config_name == "L_direct" else 60.0
        for rep in range(1, 6):
            add_run(rows, experiment="E5", config_name=config_name, mode=mode,
                    engine="serial", store="serial", sched="none", obs="deferred",
                    threads=1, seed=1, rep=rep, wall_s=base, events=events,
                    sim_time_s=sim_time)
            for store in STORES:
                for sched in SCHEDS:
                    managers = 1 if store == "central" else 4 if store == "sharded" else 0
                    workers = max(1, CORES - managers)
                    store_factor = {"orderfree": 0.80, "central": 0.58,
                                    "sharded": 0.69, "globallock": 0.50}[store]
                    placement = {"static-geo": 0.83, "static-sa": 0.88,
                                 "static-oracle": 0.92, "dynamic": 1.0,
                                 "dynamic-claim": 0.94}[sched]
                    sp = min(workers * store_factor * placement, 12.0)
                    wall = base / sp
                    add_run(rows, experiment="E5", config_name=config_name, mode=mode,
                            engine="parallel", store=store, sched=sched, obs="deferred",
                            threads=workers, seed=1, rep=rep, wall_s=wall, events=events,
                            phase_store=store, manager_threads=managers, sim_time_s=sim_time)
    write_runs(root, "E5", rows)


def generate_e7(root: Path) -> None:
    rows = []
    base_wall = BASE_WALL["M_direct"]
    base_events = scenario_counts("M_direct", 1)["pairs_created"] * 3
    for rate in RATES:
        config_name = f"E7_M_direct_R{rate}"
        factor = rate / 1e9
        events_window = 10.0 + rate / 100_000.0
        for rep in range(1, 6):
            serial_wall = base_wall * factor
            events = int(base_events * factor)
            add_run(rows, experiment="E7", config_name=config_name, mode="direct",
                    engine="serial", store="serial", sched="none", obs="deferred",
                    threads=1, seed=1, rep=rep, wall_s=serial_wall,
                    events=events, source_rate_hz=rate, events_window=events_window)
            efficiency = min(0.56, 0.25 + 0.10 * math.log10(rate / 1e7))
            for threads in sorted({t for t in (4, 8, CORES) if t <= CORES}):
                sp = threads * efficiency
                add_run(rows, experiment="E7", config_name=config_name, mode="direct",
                        engine="parallel", store="orderfree", sched="dynamic", obs="deferred",
                        threads=threads, seed=1, rep=rep,
                        wall_s=serial_wall / sp, events=events, source_rate_hz=rate,
                        events_window=events_window)
    write_runs(root, "E7", rows)


def generate_e8(root: Path) -> None:
    rows = []
    for mode in ("direct", "memory"):
        config_name = f"M_{mode}"
        base = BASE_WALL[config_name]
        for seed in range(1, 21):
            events = scenario_counts(config_name, seed)["pairs_created"] * 3
            variant_points = [("serial", "serial", "none", 1),
                              ("parallel", "orderfree", "dynamic", 1),
                              ("parallel", "orderfree", "dynamic", CORES)]
            for engine, store, sched, threads in variant_points:
                sp = 1.0 if engine == "serial" else speedup(store, threads, config_name, mode)
                add_run(rows, experiment="E8", config_name=config_name, mode=mode,
                        engine=engine, store=store, sched=sched, obs="deferred",
                        threads=threads, seed=seed, rep=1,
                        wall_s=base / sp * (1 + 0.008 * seed), events=events)
    write_runs(root, "E8", rows)


def generate_e9(root: Path) -> None:
    rows = []
    for base_config in ("micro_race", "M_memory"):
        mode = "memory"
        for cutoff in CUTOFFS:
            config_name = f"E9_{base_config}_tau{cutoff}"
            base = BASE_WALL[base_config]
            for obs in ("naive", "deferred"):
                for seed in range(1, 21):
                    events = scenario_counts(base_config, seed, cutoff)["pairs_created"] * 3
                    for engine, store, sched, threads in (
                            ("serial", "serial", "none", 1),
                            ("parallel", "orderfree", "dynamic", CORES)):
                        wall = (base if engine == "serial" else base / 7.5)
                        add_run(rows, experiment="E9", config_name=config_name, mode=mode,
                                engine=engine, store=store, sched=sched, obs=obs,
                                threads=threads, seed=seed, rep=1, wall_s=wall,
                                events=events, cutoff=cutoff, sim_time_s=10.0 if base_config == "micro_race" else 60.0,
                                source_rate_hz=1e5 if base_config == "micro_race" else 1e9)
    write_runs(root, "E9", rows)


def generate_micius(root: Path) -> None:
    # Model the standalone run, which has no experiment-driver repetition metadata.
    row = {
        "build_type": "Release", "git_dirty": False, "git_hash": "synthetic-p78",
        "hostname": HOST, "config_name": "micius", "engine": "serial",
        "store": "serial", "sched": "none", "mode": "direct", "obs": "deferred",
        "threads": 1, "seed": 1, "sim_time_s": 400,
        "metrics": {"counts": {"pairs_created": 137}, "outcomes": {"qber": 0.025}},
    }
    path = root / "raw" / "micius" / "synthetic.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [row, dict(row, hostname="another-host"), dict(row, git_hash="another-build")]
    path.write_text("".join(json.dumps(item) + "\n" for item in rows), encoding="utf-8")


def generate(root: Path) -> int:
    root = root.expanduser().resolve()
    protected_dirs = ((ROOT / "results").resolve(), (ROOT / "paper_figs").resolve())
    for protected in protected_dirs:
        if root == protected or protected in root.parents:
            raise ValueError(f"synthetic output must stay outside protected directory {protected}")
    (root / "analysis").mkdir(parents=True, exist_ok=True)
    generate_e1_e2(root)
    generate_e3(root)
    generate_e4(root)
    generate_e5(root)
    generate_e7(root)
    generate_e8(root)
    generate_e9(root)
    generate_micius(root)
    selector = {"hostname": HOST, "git_hashes": ["synthetic-p78"]}
    campaign = {"schema": 1, "label": "SYNTHETIC TEST FIXTURE",
                "physical_cores": CORES,
                "experiments": {name: dict(selector) for name in
                                ("E1", "E2", "E3", "E4", "E5", "E6", "E7", "E8", "E9", "MICIUS")}}
    campaign["experiments"]["E0"] = {"hostname": HOST, "git_hashes": []}
    campaign["experiments"]["E6"]["derived_from"] = "E5"
    (root / "campaign.json").write_text(json.dumps(campaign, indent=2) + "\n",
                                         encoding="utf-8")
    return sum(1 for _ in (root / "raw").rglob("*.jsonl"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("/tmp/nosig-synth"))
    args = parser.parse_args()
    nfiles = generate(args.out)
    print(f"generated E1-E9 synthetic input under {args.out.resolve()} ({nfiles} JSONL files)")


if __name__ == "__main__":
    main()
