#!/usr/bin/env python3
"""Generate rebuttal metrics, macros and the E10 memory scaling figure."""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
from collections import defaultdict
from pathlib import Path

import matplotlib.pyplot as plt

from _common import (DataHygieneError, OKABE_ITO, extra, set_log_axes,
                     setup_style, validate_figure)


ROOT = Path(__file__).resolve().parents[1]
EXPERIMENTS = ("E10", "E11", "E12", "E13", "E14", "E15", "E18", "E19")
EXPECTED_REPETITIONS = {"E10": 5, "E11": 5, "E12": 5, "E13": 5, "E14": 3, "E15": 5, "E18": 1, "E19": 1}
THREADS = (1, 2, 4, 8, 16)
THREAD_NAMES = {1: "One", 2: "Two", 4: "Four", 8: "Eight", 16: "Sixteen"}
POOLED_MEMORY_CONFIGS = ("M_memory", "L_memory_15s")
SCHEDULERS = (
    ("static-geo", "Static geo"),
    ("static-sa", "Static SA"),
    ("static-oracle", "Static oracle"),
    ("dynamic", "Sticky"),
    ("dynamic-claim", "Claim"),
)

# (experiment, config, mode, engine, store, scheduler, threads, observation)
Point = tuple[str, str, str, str, str, str, int, str]


def _load_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DataHygieneError(f"cannot read {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise DataHygieneError(f"expected an object in {path}")
    return value


def load_selected_rows(results: Path, campaign_path: Path) -> tuple[list[dict], list[str], list[dict]]:
    """Read configured cohorts and retain non-selected E11 rows for the audit."""
    campaign = _load_json(campaign_path)
    selectors = campaign.get("experiments")
    if not isinstance(selectors, dict):
        raise DataHygieneError(f"campaign {campaign_path} has no experiments object")
    rows: list[dict] = []
    problems: list[str] = []
    ignored_rows: list[dict] = []
    for experiment in EXPERIMENTS:
        selector = selectors.get(experiment)
        if not isinstance(selector, dict):
            problems.append(f"{experiment}: campaign selector is missing")
            continue
        directory = str(selector.get("directory", ""))
        hostname = str(selector.get("hostname", ""))
        hashes = selector.get("git_hashes", [])
        if not directory or not hostname or not isinstance(hashes, list) or not hashes:
            problems.append(f"{experiment}: campaign directory/hostname/git_hashes is incomplete")
            continue
        result_dir = results / "raw" / directory
        files = sorted(result_dir.glob("*.jsonl")) if result_dir.is_dir() else []
        if not files:
            problems.append(f"{experiment}: no result JSONL files under raw/{directory}/ yet")
        prefixes = [str(prefix).lower() for prefix in hashes if str(prefix)]
        if not prefixes:
            problems.append(f"{experiment}: campaign git_hashes has no usable prefixes")
            continue
        for path in files:
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError as exc:
                problems.append(f"{experiment}: cannot read {path}: {exc}")
                continue
            for lineno, line in enumerate(lines, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as exc:
                    problems.append(f"{experiment}: invalid JSON at {path}:{lineno}: {exc}")
                    continue
                if not isinstance(row, dict):
                    problems.append(f"{experiment}: non-object row at {path}:{lineno}")
                    continue
                git_hash = str(row.get("git_hash", "")).lower()
                if not any(git_hash.startswith(prefix) for prefix in prefixes):
                    continue
                row_experiment = extra(row).get("experiment")
                if (row_experiment not in (None, "")
                        and str(row_experiment).upper() != experiment):
                    continue
                row["_experiment"] = experiment
                row["_source"] = f"{path}:{lineno}"
                if str(row.get("hostname", "")) != hostname:
                    if experiment == "E11":
                        row["_ignored_reason"] = f"E11 selector now chooses {hostname}"
                        ignored_rows.append(row)
                    continue
                rows.append(row)
    return rows, problems, ignored_rows


def _scenario(config_name: str) -> str:
    if config_name.startswith("S_"):
        return "C144"
    if config_name.startswith("M_"):
        return "C528"
    if config_name.startswith("L_"):
        return "C1584"
    return config_name


def expected_points(root: Path, experiment_spec: Path) -> dict[Point, set[int]]:
    """Expand the requested variants, including E13's config globs."""
    spec = _load_json(experiment_spec)
    exps = spec.get("experiments", {})
    points: dict[Point, set[int]] = {}

    def configs(experiment: str) -> list[str]:
        block = exps.get(experiment, {})
        names = [Path(name).stem for name in block.get("configs", [])]
        for pattern in block.get("config_globs", []):
            names.extend(sorted(path.stem for path in root.glob(pattern)))
        return list(dict.fromkeys(names))

    def mode(config_name: str) -> str:
        try:
            cfg = _load_json(root / "configs" / "rebuttal" / f"{config_name}.json")
        except DataHygieneError:
            # Standard experiment configs live directly under configs/.
            cfg = _load_json(root / "configs" / f"{config_name}.json")
        return str(cfg.get("mode", "direct"))

    def add(experiment: str, config_name: str, run_mode: str, engine: str,
            store: str, scheduler: str, threads: int) -> None:
        point = (experiment, config_name, run_mode, engine, store, scheduler,
                 threads, "deferred")
        points[point] = set(range(1, EXPECTED_REPETITIONS[experiment] + 1))

    for config_name in configs("E10"):
        run_mode = mode(config_name)
        add("E10", config_name, run_mode, "serial", "serial", "none", 1)
        for workers in THREADS:
            add("E10", config_name, run_mode, "parallel", "orderfree", "dynamic", workers)

    add("E11", "M_memory", "memory", "serial", "serial", "none", 1)
    for scheduler, _label in SCHEDULERS:
        add("E11", "M_memory", "memory", "parallel", "orderfree", scheduler, 16)

    for config_name in configs("E12"):
        run_mode = mode(config_name)
        add("E12", config_name, run_mode, "serial", "serial", "none", 1)
        for workers in (4, 8, 16):
            add("E12", config_name, run_mode, "parallel", "orderfree", "dynamic", workers)

    for config_name in configs("E13"):
        add("E13", config_name, mode(config_name), "parallel", "orderfree", "dynamic", 16)

    for config_name in configs("E14"):
        run_mode = mode(config_name)
        add("E14", config_name, run_mode, "serial", "serial", "none", 1)
        add("E14", config_name, run_mode, "parallel", "orderfree", "dynamic", 16)
    for config_name in configs("E15"):
        run_mode = mode(config_name)
        add("E15", config_name, run_mode, "serial", "serial", "none", 1)
    for experiment in ("E18", "E19"):
        for config_name in configs(experiment):
            run_mode = mode(config_name)
            add(experiment, config_name, run_mode, "serial", "serial", "none", 1)
            add(experiment, config_name, run_mode, "parallel", "orderfree", "dynamic", 16)
    return points


def point_key(row: dict) -> Point | None:
    try:
        # Key by the config file stem: the 15 s C1584 files keep the paper names L_direct/L_memory.
        config = Path(str(row["config_file"])).stem if row.get("config_file") else str(row["config_name"])
        return (str(row["_experiment"]), config, str(row["mode"]),
                str(row["engine"]), str(row["store"]), str(row["sched"]),
                int(row["threads"]), str(row.get("obs", "")))
    except (KeyError, TypeError, ValueError):
        return None


def index_points(rows: list[dict], expected: dict[Point, set[int]]) -> tuple[dict, list[str]]:
    indexed: dict[Point, dict[int, dict]] = defaultdict(dict)
    duplicate_reps: set[tuple[Point, int]] = set()
    problems: list[str] = []
    for row in rows:
        key = point_key(row)
        if key is None:
            problems.append(f"malformed point identity at {row.get('_source', '<row>')}")
            continue
        try:
            rep = int(extra(row)["rep"])
        except (KeyError, TypeError, ValueError):
            problems.append(f"missing or invalid repetition at {row.get('_source', '<row>')}")
            continue
        if rep < 1:
            problems.append(f"invalid repetition {rep} at {row.get('_source', '<row>')}")
            continue
        if key in indexed and rep in indexed[key]:
            duplicate_reps.add((key, rep))
            indexed[key].pop(rep, None)
            problems.append(f"duplicate selected point {format_point(key)} rep={rep}")
        elif (key, rep) not in duplicate_reps:
            indexed[key][rep] = row

    for key, wanted in expected.items():
        observed = set(indexed.get(key, {}))
        missing = sorted(wanted - observed)
        if missing:
            problems.append(f"missing point repetitions: {format_point(key)}; "
                            f"have {len(observed)}/{len(wanted)}, missing {missing}")
    for key in indexed:
        if key not in expected:
            problems.append(f"unexpected selected point: {format_point(key)}")
    return indexed, problems


def format_point(key: Point) -> str:
    experiment, config, _mode, engine, store, scheduler, threads, _obs = key
    return (f"{experiment} {config} {engine}/{store}/{scheduler} "
            f"T={threads}")


def _valid_number(value) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def row_values(rows: dict[int, dict], get_value) -> dict[int, float]:
    values = {}
    for rep, row in rows.items():
        value = _valid_number(get_value(row))
        if value is not None:
            values[rep] = value
    return values


def stats(values: list[float] | tuple[float, ...]) -> dict:
    clean = [float(value) for value in values if _valid_number(value) is not None]
    if not clean:
        return {"n": 0, "mean": None, "median": None, "min": None, "max": None}
    return {"n": len(clean), "mean": statistics.fmean(clean),
            "median": statistics.median(clean), "min": min(clean), "max": max(clean)}


def _wall_cell(summary: dict, target: int) -> str:
    n = f"{summary['n']}/{target}"
    if not summary["n"]:
        return f"TBD ({n})"
    return f"{summary['median']:.3f} / {summary['mean']:.3f} ({n})"


def _median_speedup(serial: dict, parallel: dict) -> float | None:
    numerator, denominator = serial["median"], parallel["median"]
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return numerator / denominator


def _timing_summary(walls: dict[int, float]) -> dict:
    return stats(list(walls.values()))


def _repetition_counts(serial: dict, parallel: dict, target: int,
                       serial_target: int | None = None) -> str:
    return (f"Serial {serial['n']}/{serial_target or target}, "
            f"NoSig {parallel['n']}/{target}")


def _wall_values(rows: dict[int, dict], problems: list[str], label: str) -> dict[int, float]:
    values = row_values(rows, lambda row: row.get("wall_s"))
    if len(values) != len(rows):
        problems.append(f"missing or invalid wall_s for {label}")
    return values


def _matched_ratios(left: dict[int, float], right: dict[int, float]) -> list[float]:
    return [left[rep] / right[rep] for rep in sorted(left.keys() & right.keys())
            if right[rep] > 0]


def _group_rows(indexed: dict, key: Point) -> dict[int, dict]:
    return indexed.get(key, {})


def _key(experiment: str, config: str, run_mode: str, engine: str,
         scheduler: str, threads: int) -> Point:
    store = "serial" if engine == "serial" else "orderfree"
    return experiment, config, run_mode, engine, store, scheduler, threads, "deferred"


def _track_dispersion(label: str, values: list[float], problems: list[str]) -> None:
    summary = stats(values)
    if summary["n"] < 2 or summary["mean"] in (None, 0):
        return
    dispersion = (summary["max"] - summary["min"]) / abs(summary["mean"])
    if dispersion > 0.10:
        problems.append(f"dispersion >10% for {label}: range/mean={dispersion:.1%} "
                        f"({summary['min']:.6g}–{summary['max']:.6g})")


def check_count_invariance(rows: list[dict]) -> tuple[list[str], int]:
    """Check events and metrics.counts per canonical config, seed and horizon."""
    groups: dict[tuple, list[dict]] = defaultdict(list)
    problems: list[str] = []
    for row in rows:
        try:
            key = (str(row["config_hash"]), int(row["seed"]), float(row["sim_time_s"]))
        except (KeyError, TypeError, ValueError):
            problems.append(f"count invariance identity missing at {row.get('_source', '<row>')}")
            continue
        counts = (row.get("metrics") or {}).get("counts")
        if not row.get("config_hash"):
            problems.append(f"config_hash missing at {row.get('_source', '<row>')}")
        if not isinstance(counts, dict):
            problems.append(f"metrics.counts missing at {row.get('_source', '<row>')}")
        groups[key].append(row)

    checked = 0
    for key, group in sorted(groups.items(), key=lambda item: item[0]):
        if len(group) < 2:
            continue
        checked += 1
        reference = group[0]
        raw_reference_counts = (reference.get("metrics") or {}).get("counts")
        reference_counts = dict(raw_reference_counts) if isinstance(raw_reference_counts, dict) else {}
        reference_counts.pop("naive_reads", None)
        reference_events = reference.get("events")
        for row in group[1:]:
            raw_current_counts = (row.get("metrics") or {}).get("counts")
            current_counts = dict(raw_current_counts) if isinstance(raw_current_counts, dict) else {}
            current_counts.pop("naive_reads", None)
            if row.get("events") != reference_events or current_counts != reference_counts:
                variants = (f"{reference.get('_experiment')} {reference.get('engine')}/"
                            f"{reference.get('sched')} vs {row.get('_experiment')} "
                            f"{row.get('engine')}/{row.get('sched')}")
                problems.append(f"count mismatch for config_hash={key[0]} seed={key[1]} "
                                f"horizon={key[2]:g}s ({variants})")
    return problems, checked


def _get(indexed: dict, experiment: str, config: str, run_mode: str,
         engine: str, scheduler: str, threads: int) -> dict[int, dict]:
    return _group_rows(indexed, _key(experiment, config, run_mode,
                                     engine, scheduler, threads))


def _scenario_mode(config: str, mode: str) -> str:
    return f"{_scenario(config)} {mode}"


def _time_per_window(rows: dict[int, dict], problems: list[str], label: str) -> dict[int, float]:
    values: dict[int, float] = {}
    for rep, row in rows.items():
        try:
            events = float(row["events"])
            windows = float(row["windows"])
        except (KeyError, TypeError, ValueError):
            continue
        if events >= 0 and windows > 0:
            values[rep] = events / windows
    if len(values) != len(rows):
        problems.append(f"events/window not derivable for every run in {label} "
                        f"({len(values)}/{len(rows)}; windows must be positive)")
    return values


def _e13_label(config_name: str) -> str:
    if "_slack" in config_name:
        suffix = config_name.rsplit("slack", 1)[1]
        percent = {"00": "0", "01": "1", "05": "5", "10": "10"}.get(suffix, suffix)
        return f"Slack {percent}% / default period"
    if "_period" in config_name:
        period = config_name.rsplit("period", 1)[1]
        return f"2% slack / period {period}"
    return config_name


def _e13_metric(rows: dict[int, dict], name: str, getter) -> dict[int, float]:
    return row_values(rows, getter)


def _barrier_share(row: dict) -> float | None:
    barrier = _valid_number((row.get("phase_s") or {}).get("barrier"))
    workers = _valid_number(row.get("threads"))
    wall = _valid_number(row.get("wall_s"))
    if barrier is None or workers is None or wall is None or workers <= 0 or wall <= 0:
        return None
    return barrier / (workers * wall)


def _compress_ints(values: list[int]) -> str:
    if not values:
        return "none"
    ordered = sorted(set(values))
    spans: list[str] = []
    start = previous = ordered[0]
    for value in ordered[1:]:
        if value == previous + 1:
            previous = value
            continue
        spans.append(str(start) if start == previous else f"{start}-{previous}")
        start = previous = value
    spans.append(str(start) if start == previous else f"{start}-{previous}")
    return ",".join(spans)


def _source_summary(rows: list[dict], fallback: str = "no selected source rows") -> str:
    """Describe exact result cohorts and line ranges compactly for the audit table."""
    if not rows:
        return fallback
    groups: dict[tuple, dict] = {}
    for row in rows:
        config = (Path(str(row["config_file"])).stem if row.get("config_file")
                  else str(row.get("config_name", "unknown")))
        source = str(row.get("_source", "unknown source"))
        path, separator, line_text = source.rpartition(":")
        line = int(line_text) if separator and line_text.isdigit() else None
        key = (str(row.get("_experiment", "?")), str(row.get("hostname", "?")),
               config, str(row.get("engine", "?")), str(row.get("store", "?")),
               str(row.get("sched", "?")), row.get("threads"), path or source)
        group = groups.setdefault(key, {"reps": [], "lines": []})
        try:
            group["reps"].append(int(extra(row).get("rep")))
        except (TypeError, ValueError):
            pass
        if line is not None:
            group["lines"].append(line)
    descriptions = []
    for key, group in sorted(groups.items(), key=lambda item: str(item[0])):
        experiment, host, config, engine, store, scheduler, threads, path = key
        thread_text = f" T={threads}" if threads is not None else ""
        reps = _compress_ints(group["reps"])
        lines = _compress_ints(group["lines"])
        descriptions.append(
            f"{experiment}/{host}/{config} {engine}/{store}/{scheduler}{thread_text} "
            f"reps={reps} ({path}:{lines})")
    return "; ".join(descriptions)


def _point_source(indexed: dict, experiment: str, config: str, run_mode: str,
                  engine: str, scheduler: str, threads: int,
                  hosts: dict[str, str]) -> tuple[dict[int, dict], dict[int, float], str]:
    point_rows = _get(indexed, experiment, config, run_mode, engine, scheduler, threads)
    walls = row_values(point_rows, lambda row: row.get("wall_s"))
    host = hosts.get(experiment, "unknown")
    store = "serial" if engine == "serial" else "orderfree"
    fallback = (f"{experiment}/{host}/{config} {engine}/{store}/{scheduler} "
                f"T={threads} (no selected rows)")
    return point_rows, walls, _source_summary(list(point_rows.values()), fallback)


def _mean(values: dict[int, float] | list[float]) -> float | None:
    sample = list(values.values()) if isinstance(values, dict) else values
    return statistics.fmean(sample) if sample else None


def _dispersion_cell(summary: dict) -> str:
    if summary["n"] < 2 or summary["mean"] in (None, 0):
        return "TBD"
    dispersion = (summary["max"] - summary["min"]) / abs(summary["mean"])
    return f"{dispersion:.1%}"


def _format_value(value, kind: str) -> str:
    if value is None:
        return r"\textbf{TBD}"
    if isinstance(value, float) and not math.isfinite(value):
        return r"\textbf{TBD}"
    if kind == "speedup":
        return f"{value:.1f}" if value >= 1 else f"{value:.2f}"
    if kind == "percent":
        return f"{value:.1f}"
    if kind == "signed_percent":
        return f"{value:+.1f}"
    if kind == "count":
        return f"{value:,.0f}"
    if kind == "raw":
        return f"{value:g}"
    if kind == "one_decimal":
        return f"{value:.1f}"
    if kind == "text":
        escaped = str(value)
        for char, replacement in (("\\", r"\textbackslash{}"), ("&", r"\&"),
                                  ("%", r"\%"), ("$", r"\$"), ("#", r"\#"),
                                  ("_", r"\_"), ("{", r"\{"), ("}", r"\}")):
            escaped = escaped.replace(char, replacement)
        return escaped
    return f"{value:.3f}"


def _config_lps(root: Path, config_name: str) -> tuple[int | None, str]:
    candidates = (root / "configs" / "rebuttal" / f"{config_name}.json",
                  root / "configs" / f"{config_name}.json")
    config_path = next((path for path in candidates if path.is_file()), None)
    if config_path is None:
        return None, f"configs/{config_name}.json (missing)"
    config = _load_json(config_path)
    constellation = config.get("constellation", {})
    ground = config.get("ground", {})
    try:
        satellites = int(constellation["planes"]) * int(constellation["sats_per_plane"])
        if isinstance(ground.get("stations"), list):
            stations = len(ground["stations"])
        elif isinstance(ground.get("regions"), list):
            regions = ground["regions"]
            stations_per_region = ground.get("stations_per_region")
            stations = (len(regions) * int(stations_per_region) if stations_per_region is not None
                        else sum(int(region["count"]) for region in regions))
        elif "stations_per_region" in ground:
            cpp_config = (root / "src" / "core" / "config.cpp").read_text(encoding="utf-8")
            start = cpp_config.index("std::vector<RegionConfig> default_regions()")
            end = cpp_config.index("\n}\n", start)
            default_block = cpp_config[start:end]
            default_regions = sum(line.lstrip().startswith("{") for line in default_block.splitlines())
            stations = int(ground["stations_per_region"]) * default_regions
        else:
            return None, str(config_path)
        return satellites + stations, str(config_path)
    except (KeyError, TypeError, ValueError, OSError, DataHygieneError):
        return None, str(config_path)


def build_analysis(rows: list[dict], indexed: dict, expected: dict[Point, set[int]],
                   initial_problems: list[str], ignored_rows: list[dict] | None = None,
                   hosts: dict[str, str] | None = None,
                   root: Path = ROOT) -> tuple[str, str, dict, list[str]]:
    problems = list(initial_problems)
    ignored_rows = ignored_rows or []
    hosts = hosts or {}
    for key, point_rows in indexed.items():
        wall = _wall_values(point_rows, problems, format_point(key))
        _track_dispersion(f"{format_point(key)} wall_s", list(wall.values()), problems)

    count_problems, count_groups = check_count_invariance(rows)
    problems.extend(count_problems)
    macro_records: list[dict] = []

    def macro(name: str, value, kind: str, n: str, sources: str) -> None:
        if isinstance(value, float) and not math.isfinite(value):
            value = None
        macro_records.append({"name": name, "value": value, "kind": kind,
                              "n": n, "sources": sources})

    outliers: list[str] = []
    outlier_excess: list[float] = []

    def audit_serial(rows: list[dict], median: float | None, config: str, cohort: str) -> None:
        if median is None or median <= 0:
            return
        for row in rows:
            wall = _valid_number(row.get("wall_s"))
            if wall is None or wall <= median + 0.15 * median:
                continue
            timestamp = row.get("timestamp") or "unavailable"
            outlier_excess.append(100.0 * (wall / median - 1.0))
            outliers.append(
                f"| {row['_experiment']}/{row['hostname']}/{config} | {extra(row).get('rep', '?')} "
                f"| {timestamp} | {wall:.3f} | {median:.3f} | {wall / median - 1:+.1%} "
                f"| {cohort} | {row['_source']} |")

    md = ["# Rebuttal experiment analysis (E10–E15)", "",
          "Each speedup is the median Serial wall time divided by the median NoSig wall time "
          "for the same config and host. C528 and C1584 memory scaling on ws2 pool the E10 "
          "and E15 Serial runs by config. Other speedups use their experiment's own Serial runs.",
          "E11 Min and Max are the extremes of ratios paired by repetition. E13 wall comparisons "
          "use medians. The wall timing tables also show arithmetic means. Serial dispersion "
          "is (max − min)/mean.",
          "Selected result rows use the host and git hash in the campaign selector.",
          f"Count invariance compared {count_groups} multi-row groups by config hash, seed, and horizon. "
          "The comparison excludes the diagnostic counter metrics.counts.naive_reads.", ""]

    md += ["## E10 — Memory scaling and Serial reference times", "",
           "The selected reference uses all available runs for each pool. The E10 and E15 "
           "cohorts are also shown separately. C144 uses E10 Serial.",
           "", "| Scenario | Serial reference | Median / mean wall (s) | Dispersion |",
           "|---|---|---:|---:|"]
    e10_configs = sorted({key[1] for key in expected if key[0] == "E10"})
    e10_speedup: dict[tuple[str, int], float] = {}
    e10_macro_sources: dict[tuple[str, int], str] = {}
    e10_macro_n: dict[tuple[str, int], str] = {}
    e10_series: dict[str, list[tuple[int, float]]] = defaultdict(list)
    pooled_counts: dict[str, int] = {}
    pooled_sources: list[str] = []
    e10_speed_rows_md: list[str] = []
    for config in e10_configs:
        serial_rows, e10_walls, e10_source = _point_source(
            indexed, "E10", config, "memory", "serial", "none", 1, hosts)
        e10_serial = _timing_summary(e10_walls)
        scenario = _scenario(config)
        md.append(f"| {scenario} | E10 | {_wall_cell(e10_serial, 5)} | "
                  f"{_dispersion_cell(e10_serial)} |")
        selected_serial = e10_serial
        selected_source = e10_source
        selected_rows = [serial_rows[rep] for rep in e10_walls]
        serial_target = 5
        cohort = "E10"
        e15_serial = None
        if config in POOLED_MEMORY_CONFIGS:
            e15_rows, e15_walls, e15_source = _point_source(
                indexed, "E15", config, "memory", "serial", "none", 1, hosts)
            if e15_walls and hosts.get("E15") != hosts.get("E10"):
                problems.append(f"E15 {config}: Serial host differs from E10; excluded from pool")
                e15_walls = {}
                e15_source += " (excluded: host differs from E10)"
            e15_serial = _timing_summary(e15_walls)
            selected_serial = stats([*e10_walls.values(), *e15_walls.values()])
            selected_rows.extend(e15_rows[rep] for rep in e15_walls)
            selected_source = f"{e10_source}; {e15_source}"
            serial_target = 10
            cohort = "E10 + E15"
            pooled_counts[config] = selected_serial["n"]
            pooled_sources.append(selected_source)
            md.append(f"| {scenario} | E15 | {_wall_cell(e15_serial, 5)} | "
                      f"{_dispersion_cell(e15_serial)} |")
            md.append(f"| {scenario} | E10 + E15 (used) | {_wall_cell(selected_serial, serial_target)} "
                      f"| {_dispersion_cell(selected_serial)} |")

        audit_serial(selected_rows, selected_serial["median"], config, cohort)
        for workers in THREADS:
            _, parallel_walls, parallel_source = _point_source(
                indexed, "E10", config, "memory", "parallel", "dynamic", workers, hosts)
            parallel = _timing_summary(parallel_walls)
            speedup = _median_speedup(selected_serial, parallel)
            if speedup is not None:
                e10_speedup[(config, workers)] = speedup
                e10_series[config].append((workers, speedup))
            macro_name = f"memSpeedup{config[0]}{THREAD_NAMES[workers]}"
            n_text = _repetition_counts(selected_serial, parallel, 5, serial_target)
            source = f"{selected_source}; {parallel_source}"
            e10_macro_sources[(config, workers)] = source
            e10_macro_n[(config, workers)] = n_text
            macro(macro_name, speedup, "speedup", n_text, source)
            if workers == 16 and config in POOLED_MEMORY_CONFIGS:
                efficiency = 100.0 * speedup / workers if speedup is not None else None
                macro(f"memEff{config[0]}Sixteen", efficiency, "percent", n_text, source)

            e10_speed = _median_speedup(e10_serial, parallel)
            e15_speed = ("—" if e15_serial is None
                         else _format_value(_median_speedup(e15_serial, parallel), "speedup"))
            e10_speed_rows_md.append(
                f"| {scenario} / {workers} | {_wall_cell(parallel, 5)} "
                f"| {_format_value(e10_speed, 'speedup')} | {e15_speed} "
                f"| {_format_value(speedup, 'speedup')} |")
            _track_dispersion(f"E10 {config} T={workers} paired speedup",
                              _matched_ratios(e10_walls, parallel_walls), problems)

    m_runs, l_runs = (pooled_counts.get(config, 0) for config in POOLED_MEMORY_CONFIGS)
    common_runs = m_runs if m_runs and m_runs == l_runs else None
    macro("rebSerialRuns", common_runs, "count", f"C528 {m_runs}/10, C1584 {l_runs}/10",
          "; ".join(pooled_sources))
    md += ["", "| Scenario / threads | NoSig median / mean wall (s) | Speedup with E10 Serial "
           "| Speedup with E15 Serial | Speedup used by macros |",
           "|---|---:|---:|---:|---:|", *e10_speed_rows_md]

    md += ["", "## E11 — C528 memory scheduler speedups at 16 threads", "",
           "Min and Max use the E11 Serial and NoSig walls matched by repetition.",
           "", "| Scheduler | Serial median / mean wall (s) | NoSig median / mean wall (s) "
           "| Speedup | Paired min | Paired max | Paired n |", "|---|---:|---:|---:|---:|---:|---:|"]
    e11_serial_rows, e11_walls, e11_serial_source = _point_source(
        indexed, "E11", "M_memory", "memory", "serial", "none", 1, hosts)
    e11_serial = _timing_summary(e11_walls)
    audit_serial(list(e11_serial_rows.values()), e11_serial["median"], "M_memory", "E11")
    for scheduler, label in SCHEDULERS:
        _, parallel_walls, parallel_source = _point_source(
            indexed, "E11", "M_memory", "memory", "parallel", scheduler, 16, hosts)
        parallel = _timing_summary(parallel_walls)
        speedup = _median_speedup(e11_serial, parallel)
        ratios = _matched_ratios(e11_walls, parallel_walls)
        summary = stats(ratios)
        stem = {"static-geo": "Geo", "static-sa": "SA", "static-oracle": "Oracle",
                "dynamic": "Sticky", "dynamic-claim": "Claim"}[scheduler]
        sources = f"{e11_serial_source}; {parallel_source}"
        n_text = f"{len(ratios)}/5 paired repetitions"
        macro(f"memSched{stem}", speedup, "speedup",
              _repetition_counts(e11_serial, parallel, 5), sources)
        for suffix, value in (("Min", summary["min"]), ("Max", summary["max"])):
            macro(f"memSched{stem}{suffix}", value, "speedup", n_text, sources)
        md.append("| " + " | ".join((label,
            _wall_cell(e11_serial, 5), _wall_cell(parallel, 5),
            _format_value(speedup, "speedup"),
            _format_value(summary["min"], "speedup"),
            _format_value(summary["max"], "speedup"), n_text)) + " |")
        _track_dispersion(f"E11 {scheduler} paired speedup", ratios, problems)

    md += ["", "## E12 — Reduced source rate at 5.9 MHz, C528", "",
           "The events per window macros use the mean of events/windows from the 16-thread NoSig rows.",
           "", "| Mode | Threads | Serial median / mean wall (s) | NoSig median / mean wall (s) "
           "| Speedup | Events/window |", "|---|---:|---:|---:|---:|---:|"]
    e12_windows: dict[str, tuple[float | None, dict[int, dict], dict[int, float]]] = {}
    e12_configs = sorted({key[1] for key in expected if key[0] == "E12"})
    for config in e12_configs:
        run_mode = "memory" if "memory" in config else "direct"
        serial_rows, serial_walls, serial_source = _point_source(
            indexed, "E12", config, run_mode, "serial", "none", 1, hosts)
        serial = _timing_summary(serial_walls)
        audit_serial(list(serial_rows.values()), serial["median"], config, "E12")
        mode_name = "Memory" if run_mode == "memory" else "Direct"
        for workers in (4, 8, 16):
            parallel_rows, parallel_walls, parallel_source = _point_source(
                indexed, "E12", config, run_mode, "parallel", "dynamic", workers, hosts)
            parallel = _timing_summary(parallel_walls)
            speedup = _median_speedup(serial, parallel)
            window_values = _time_per_window(parallel_rows, problems, f"E12 {config} T={workers}")
            window_mean = _mean(window_values)
            if workers == 16:
                e12_windows[mode_name] = (window_mean, parallel_rows, window_values)
            macro(f"lowRate{mode_name}{THREAD_NAMES[workers]}", speedup, "speedup",
                  _repetition_counts(serial, parallel, 5),
                  f"{serial_source}; {parallel_source}")
            md.append("| " + " | ".join((mode_name, str(workers),
                _wall_cell(serial, 5), _wall_cell(parallel, 5),
                _format_value(speedup, "speedup"),
                _format_value(window_mean, "count"))) + " |")
            _track_dispersion(f"E12 {config} T={workers} speedup",
                              _matched_ratios(serial_walls, parallel_walls), problems)
    for mode_name in ("Direct", "Memory"):
        window_mean, point_rows, window_values = e12_windows.get(mode_name, (None, {}, {}))
        config = next((name for name in e12_configs if ("memory" in name) == (mode_name == "Memory")),
                      "M_memory_R5p9MHz" if mode_name == "Memory" else "M_direct_R5p9MHz")
        source = _source_summary(list(point_rows.values()),
            f"E12/{hosts.get('E12', 'unknown')}/{config} parallel/orderfree/dynamic T=16 (no selected rows)")
        macro(f"lowRateEventsPerWindow{mode_name}", window_mean, "count",
              f"{len(window_values)}/5 at 16 threads", source)

    # E13 compares requested slack/period variants with the named default config.
    md += ["", "## E13 — Sticky scheduler sensitivity", "",
           "Slack spread is (largest median wall − smallest median wall)/default median wall "
           "across 0%, 1%, 2%, 5%, and 10% slack.",
           "Period changes compare median walls with the default config (`M_direct.json` or `L_direct_15s.json`).",
           "", "| Scenario | Slack spread | Period 0 slowdown | Period 4 slowdown | Period 40 change | Moved LP mean | Reassignments | LPs |",
           "|---|---:|---:|---:|---:|---:|---:|---:|"]
    e13_timing_rows: list[str] = []
    e13_names = {"M": "M_direct", "L": "L_direct_15s"}
    for short, base in e13_names.items():
        e13_data: dict[str, tuple[dict[int, dict], dict, str]] = {}
        for config in (base, f"{base}_slack00", f"{base}_slack01", f"{base}_slack05",
                       f"{base}_slack10", f"{base}_period0", f"{base}_period4", f"{base}_period40"):
            point_rows, walls, source = _point_source(
                indexed, "E13", config, "direct", "parallel", "dynamic", 16, hosts)
            timing = _timing_summary(walls)
            e13_data[config] = (point_rows, timing, source)
            e13_timing_rows.append(f"| {config} | {_wall_cell(timing, 5)} |")
        default_rows, default_timing, default_source = e13_data[base]
        default_median = default_timing["median"]
        slack_configs = [f"{base}_slack00", f"{base}_slack01", base,
                         f"{base}_slack05", f"{base}_slack10"]
        slack_medians = [e13_data[config][1]["median"] for config in slack_configs]
        slack_spread = (100.0 * (max(slack_medians) - min(slack_medians)) / default_median
                        if default_median and all(value is not None for value in slack_medians) else None)
        slack_sources = "; ".join(e13_data[config][2] for config in slack_configs)
        slack_n = ", ".join(f"{suffix}:{e13_data[config][1]['n']}/5"
                             for suffix, config in zip(("0", "1", "2", "5", "10"), slack_configs))
        period_values: dict[str, float | None] = {}
        for period, name in (("0", "ZeroSlowdown"), ("4", "FourSlowdown"), ("40", "FortyChange")):
            period_config = f"{base}_period{period}"
            _, period_timing, period_source = e13_data[period_config]
            period_ratio = _median_speedup(period_timing, default_timing)
            period_values[period] = (100.0 * (period_ratio - 1.0)
                                     if period_ratio is not None else None)
            macro(f"stickyPeriod{name}{short}",
                  period_values[period], "signed_percent" if period == "40" else "percent",
                  f"default {default_timing['n']}/5; period {period_timing['n']}/5",
                  f"{default_source}; {period_source}")
        macro(f"stickySlackSpread{short}", slack_spread, "percent", slack_n, slack_sources)

        moved_values = row_values(default_rows, lambda row: extra(row).get("moved_lps_mean"))
        reassign_values = row_values(default_rows, lambda row: extra(row).get("reassignments"))
        moved_mean, reassign_mean = _mean(moved_values), _mean(reassign_values)
        macro(f"stickyMovedDefault{short}", moved_mean, "one_decimal",
              f"{len(moved_values)}/5", default_source)
        macro(f"stickyReassignDefault{short}", reassign_mean, "count",
              f"{len(reassign_values)}/5", default_source)
        lp_total, config_source = _config_lps(root, base)
        macro(f"stickyLPs{short}", lp_total, "count", "1 config", config_source)

        md.append("| " + " | ".join((
            _scenario(base),
            _format_value(slack_spread, "percent") + ("%" if slack_spread is not None else ""),
            _format_value(period_values["0"], "percent") + ("%" if period_values["0"] is not None else ""),
            _format_value(period_values["4"], "percent") + ("%" if period_values["4"] is not None else ""),
            _format_value(period_values["40"], "signed_percent") + ("%" if period_values["40"] is not None else ""),
            _format_value(moved_mean, "one_decimal"), _format_value(reassign_mean, "count"),
            _format_value(lp_total, "count"))) + " |")
    md += ["", "| Config | NoSig median / mean wall (s) |", "|---|---:|", *e13_timing_rows]

    # E14 larger C1584 runs; the 15 s memory speedup aliases the selected E10 value.
    md += ["", "## E14 — C1584 direct and memory horizons", "",
           "The 15 s memory speedup is the selected E10 C1584 16-thread value (`memSpeedupLSixteen`).",
           "", "| Config | Serial median / mean wall (s) | NoSig median / mean wall (s) | Speedup |",
           "|---|---:|---:|---:|"]
    e14_metrics: dict[str, tuple[float | None, str, str]] = {}
    for config in ("L_direct_15s", "L_direct", "L_memory"):
        run_mode = "memory" if "memory" in config else "direct"
        serial_rows, serial_walls, serial_source = _point_source(
            indexed, "E14", config, run_mode, "serial", "none", 1, hosts)
        _, parallel_walls, parallel_source = _point_source(
            indexed, "E14", config, run_mode, "parallel", "dynamic", 16, hosts)
        serial, parallel = _timing_summary(serial_walls), _timing_summary(parallel_walls)
        audit_serial(list(serial_rows.values()), serial["median"], config, "E14")
        speedup = _median_speedup(serial, parallel)
        n_text = _repetition_counts(serial, parallel, 3)
        e14_metrics[config] = (speedup, n_text, f"{serial_source}; {parallel_source}")
        md.append("| " + " | ".join((config,
            _wall_cell(serial, 3), _wall_cell(parallel, 3),
            _format_value(speedup, "speedup"))) + " |")
        _track_dispersion(f"E14 {config} speedup", _matched_ratios(serial_walls, parallel_walls), problems)
    for config, macro_name in (("L_direct_15s", "longDirectSpeedupFifteen"),
                               ("L_direct", "longDirectSpeedupSixty"),
                               ("L_memory", "longMemorySpeedupSixty")):
        speedup, n_text, source = e14_metrics[config]
        macro(macro_name, speedup, "speedup", n_text, source)
    mem15 = e10_speedup.get(("L_memory_15s", 16))
    mem15_sources = e10_macro_sources.get(
        ("L_memory_15s", 16),
        "E10/ws2/L_memory_15s Serial and parallel T=16 (no selected source rows)")
    macro("longMemorySpeedupFifteen", mem15, "speedup",
          e10_macro_n.get(("L_memory_15s", 16), "0/5"),
          mem15_sources + " (same value as memSpeedupLSixteen)")

    # E18/E19: C1584 at 600 s (one Serial and one NoSig 16 run each).
    md += ["", "## E18/E19 — C1584 at 600 s", "",
           "| Config | Serial wall (s) | NoSig 16 wall (s) | Speedup |", "|---|---:|---:|---:|"]
    for experiment, config, macro_name in (("E18", "L_direct_600s", "longDirectSpeedupSixHundred"),
                                           ("E19", "L_memory_600s", "longMemorySpeedupSixHundred")):
        run_mode = "memory" if "memory" in config else "direct"
        _, serial_walls, serial_source = _point_source(
            indexed, experiment, config, run_mode, "serial", "none", 1, hosts)
        _, parallel_walls, parallel_source = _point_source(
            indexed, experiment, config, run_mode, "parallel", "dynamic", 16, hosts)
        serial, parallel = _timing_summary(serial_walls), _timing_summary(parallel_walls)
        speedup = _median_speedup(serial, parallel)
        macro(macro_name, speedup, "speedup", _repetition_counts(serial, parallel, 1),
              f"{serial_source}; {parallel_source}")
        md.append("| " + " | ".join((config, _wall_cell(serial, 1), _wall_cell(parallel, 1),
                                     _format_value(speedup, "speedup"))) + " |")

    # E16: dynamic vs frozen (t=0) contact plan on C528, one Serial run per horizon.
    e16_path = ROOT / "results" / "raw" / "e16" / "yiting.jsonl"
    e16: dict[str, dict] = {}
    try:
        for line in e16_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                e16[str(row.get("config_name"))] = row
    except (OSError, json.JSONDecodeError) as exc:
        problems.append(f"cannot read {e16_path}: {exc}")

    def station_load(row: dict) -> dict[int, float]:
        load: dict[int, float] = {}
        for first, second, count in extra(row).get("station_pair_counts", []):
            load[first] = load.get(first, 0.0) + count
            load[second] = load.get(second, 0.0) + count
        return load

    md += ["", "## E16 — frozen t=0 contact plan vs dynamic plan (C528, Serial, seed 1)", "",
           "Station load is the emitted pairs touching a station; misattributed load is half the L1",
           "distance between normalized station shares. Unserved stations have load only in the dynamic run.",
           "", "| Mode | Horizon | Misattributed load (%) | Unserved stations | Delivered pairs frozen/dynamic - 1 (%) |",
           "|---|---:|---:|---:|---:|"]
    for run_mode, word in (("direct", "Direct"), ("memory", "Memory")):
        for seconds in (60, 150, 300, 600):
            dynamic = e16.get(f"E16_M_{run_mode}_dynamic_{seconds}s")
            frozen = e16.get(f"E16_M_{run_mode}_frozen_{seconds}s")
            moved = unserved = delivered_err = None
            if dynamic and frozen:
                d_load, f_load = station_load(dynamic), station_load(frozen)
                d_sum, f_sum = sum(d_load.values()), sum(f_load.values())
                keys = set(d_load) | set(f_load)
                if d_sum and f_sum:
                    moved = 50.0 * sum(abs(d_load.get(k, 0) / d_sum - f_load.get(k, 0) / f_sum) for k in keys)
                unserved = float(sum(1 for k in keys if d_load.get(k, 0) > 0 and f_load.get(k, 0) == 0))
                d_pairs = dynamic["metrics"]["counts"].get("delivered_pairs", 0)
                f_pairs = frozen["metrics"]["counts"].get("delivered_pairs", 0)
                if d_pairs:
                    delivered_err = 100.0 * (f_pairs / d_pairs - 1.0)
            else:
                problems.append(f"E16 {run_mode} {seconds} s: missing dynamic or frozen row")
            md.append("| " + " | ".join((run_mode, f"{seconds} s", _format_value(moved, "percent"),
                _format_value(unserved, "count"), _format_value(delivered_err, "signed_percent"))) + " |")
            if seconds == 600:
                src = f"{e16_path.relative_to(ROOT)} E16_M_{run_mode}_{{dynamic,frozen}}_600s"
                macro(f"frozenLoadMoved{word}", moved, "percent", "1", src)
                macro(f"frozenUnserved{word}", unserved, "count", "1", src)
                if run_mode == "memory":
                    macro("frozenDeliveredErrMemory", delivered_err, "signed_percent", "1", src)

    # E17 memory: Parallel SeQUeNCe per-rank load at 1 and 16 MPI ranks (ws2, campaign e17-memory).
    psq_host = (hosts or {}).get("E17") or "ws2"
    psq_campaign = "e17-memory" if psq_host == "ws2" else f"e17-memory-{psq_host}"
    psq_path = ROOT / "results" / "raw" / "e17" / f"{psq_host}-memory-sequence.jsonl"
    psq_rows: dict[int, dict] = {}
    try:
        for line in psq_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                if extra(row).get("campaign") == psq_campaign:
                    psq_rows[len(extra(row).get("rank_performance", []))] = row
    except (OSError, json.JSONDecodeError) as exc:
        problems.append(f"cannot read {psq_path}: {exc}")
    md += ["", f"## E17 — Parallel SeQUeNCe per-rank load (C144 memory, 0.25 s, {psq_host}, campaign {psq_campaign})", "",
           "| MPI ranks | Wall (s) | Busiest rank events (%) | Ranks with 0 events | Busiest rank compute (s) | Sum of rank compute (s) | Mean communication/wait (s) |",
           "|---:|---:|---:|---:|---:|---:|---:|"]
    psq_stats: dict[int, dict[str, float]] = {}
    for ranks in sorted(psq_rows):
        perf = extra(psq_rows[ranks])["rank_performance"]
        events = [float(r.get("events") or 0) for r in perf]
        compute = [float(r.get("computing_s") or 0) for r in perf]
        comm = [float(r.get("communication_s") or 0) for r in perf]
        rank_stats = {"wall": float(psq_rows[ranks]["wall_s"]),
                 "busiest_pct": 100.0 * max(events) / sum(events) if sum(events) else None,
                 "idle": float(sum(1 for e in events if e == 0)),
                 "busiest_compute": max(compute), "sum_compute": sum(compute),
                 "comm_mean": sum(comm) / len(comm)}
        psq_stats[ranks] = rank_stats
        md.append("| " + " | ".join((str(ranks), _format_value(rank_stats["wall"], "count"),
            _format_value(rank_stats["busiest_pct"], "percent"), _format_value(rank_stats["idle"], "count"),
            _format_value(rank_stats["busiest_compute"], "count"), _format_value(rank_stats["sum_compute"], "count"),
            _format_value(rank_stats["comm_mean"], "count"))) + " |")
    src = f"{psq_path.relative_to(ROOT)} campaign {psq_campaign} extra.rank_performance"
    one, sixteen = psq_stats.get(1, {}), psq_stats.get(16, {})
    macro("psqBusiestRankPctSixteen", sixteen.get("busiest_pct"), "percent", "1", src)
    macro("psqIdleRanksSixteen", sixteen.get("idle"), "count", "1", src)
    macro("psqBusiestComputeOne", one.get("busiest_compute"), "count", "1", src)
    macro("psqBusiestComputeSixteen", sixteen.get("busiest_compute"), "count", "1", src)
    macro("psqSumComputeSixteen", sixteen.get("sum_compute"), "count", "1", src)
    macro("psqCommMeanSixteen", sixteen.get("comm_mean"), "count", "1", src)

    macro("rebMaxSlowdownPct", max(outlier_excess) if outlier_excess else None, "count", "all",
          "largest Serial wall above its reference median (Interference outliers table)")

    # Direct vs memory on the same host and workload size (C1584, 15 s): Serial event rate,
    # events per window, and the lock share of NoSig 16-worker time.
    md += ["", "## Direct vs memory on one host (C1584, 15 s)", "",
           "| Mode | Serial Mevents/s (median) | Events per window (NoSig 16) | Lock share of worker time (%, median) |",
           "|---|---:|---:|---:|"]
    for word, experiment, config, run_mode in (("Direct", "E14", "L_direct_15s", "direct"),
                                               ("Memory", "E10", "L_memory_15s", "memory")):
        serial_rows = _get(indexed, experiment, config, run_mode, "serial", "none", 1)
        if experiment == "E10":
            serial_rows = {**serial_rows, **{100 + k: v for k, v in
                           _get(indexed, "E15", config, run_mode, "serial", "none", 1).items()}}
        par_rows = _get(indexed, experiment, config, run_mode, "parallel", "dynamic", 16)
        rates = [row["events"] / row["wall_s"] for row in serial_rows.values()
                 if _valid_number(row.get("events")) and _valid_number(row.get("wall_s"))]
        per_window = [row["events"] / row["windows"] for row in par_rows.values()
                      if _valid_number(row.get("events")) and _valid_number(row.get("windows"))]
        shares = []
        for row in par_rows.values():
            phase = row.get("phase_s") or (row.get("phases") or {}).get("phase_s") or {}
            total = sum(v for v in phase.values() if _valid_number(v) is not None)
            if total and _valid_number(phase.get("lock")) is not None:
                shares.append(100.0 * phase["lock"] / total)
        rate = statistics.median(rates) / 1e6 if rates else None
        window = statistics.median(per_window) if per_window else None
        share = statistics.median(shares) if shares else None
        src = f"{experiment}/{config} Serial and NoSig T=16 rows (phases.phase_s)"
        macro(f"serialRate{word}L", rate, "one_decimal", f"{len(rates)}", src)
        macro(f"eventsPerWindow{word}L", window, "count", f"{len(per_window)}", src)
        macro(f"lockShare{word}L", share, "percent", f"{len(shares)}", src)
        md.append("| " + " | ".join((run_mode, _format_value(rate, "one_decimal"),
            _format_value(window, "count"), _format_value(share, "percent"))) + " |")

    # Contended lock acquisitions in the paper's E5 cohort (C1584 direct, Order-free + Sticky,
    # 16 workers): the same rows as the paper's orderfreeLockWaitPct.
    paper_campaign = _load_json(ROOT / "analysis" / "campaign.json")["experiments"].get("E5", {})
    e5_prefixes = [str(h).lower() for h in paper_campaign.get("git_hashes", [])]
    e5_host = str(paper_campaign.get("hostname", ""))
    e5_path = ROOT / "results" / "raw" / "e5" / f"{e5_host}.jsonl"
    fractions: list[float] = []
    try:
        for line in e5_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            stats_ = extra(row).get("lock_stats") or {}
            if (str(row.get("git_hash", "")).lower().startswith(tuple(e5_prefixes))
                    and str(row.get("config_name", "")).startswith("L_") and row.get("mode") == "direct"
                    and row.get("store") == "orderfree" and row.get("sched") == "dynamic"
                    and row.get("threads") == 16 and stats_.get("acquisitions")):
                fractions.append(100.0 * stats_["contended"] / stats_["acquisitions"])
    except (OSError, json.JSONDecodeError) as exc:
        problems.append(f"cannot read {e5_path}: {exc}")
    contended = statistics.median(fractions) if fractions else None
    macro("orderfreeContendedPct", None if contended is None else float(f"{contended:.2g}"), "raw",
          f"{len(fractions)}", f"{e5_path.relative_to(ROOT)} E5 L_direct orderfree dynamic T=16 extra.lock_stats")
    md += ["", "## Contended lock acquisitions (paper E5 cohort, C1584 direct, Order-free + Sticky, T=16)", "",
           f"Median contended/total acquisitions over {len(fractions)} runs: "
           f"{'TBD' if contended is None else f'{contended:.3g}%'}."]

    # The paper's matched C1584 memory cohort (16 cores): mean Serial / mean NoSig wall time,
    # the paper's definition; cited next to the new E10 value.
    matched_path = ROOT / "results" / "raw" / "e3m_matched" / "gpu4.jsonl"
    serial_walls_m: list[float] = []
    parallel_walls_m: list[float] = []
    try:
        for line in matched_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("config_name") != "L_memory" or not str(row.get("git_hash", "")).startswith("0dd58fc"):
                continue
            if row.get("engine") == "serial":
                serial_walls_m.append(float(row["wall_s"]))
            elif row.get("store") == "orderfree" and row.get("threads") == 16:
                parallel_walls_m.append(float(row["wall_s"]))
    except (OSError, json.JSONDecodeError, KeyError, ValueError) as exc:
        problems.append(f"cannot read {matched_path}: {exc}")
    matched = (statistics.fmean(serial_walls_m) / statistics.fmean(parallel_walls_m)
               if serial_walls_m and parallel_walls_m else None)
    macro("paperMatchedMemSpeedupL", matched, "speedup",
          f"Serial {len(serial_walls_m)}, NoSig {len(parallel_walls_m)}",
          f"{matched_path.relative_to(ROOT)} L_memory 0dd58fc, mean Serial / mean NoSig T=16")

    # C1584 topology changes from nosig-contacts (results/raw/e18/contacts_L_<T>s.txt).
    md += ["", "## C1584 topology changes (nosig-contacts, seed 1)", "",
           "| Horizon | Contacts | Starts | Ends | Visible-set changes | Turnover vs t=0 contacts |",
           "|---:|---:|---:|---:|---:|---:|"]
    for seconds, word in ((15, "Fifteen"), (60, "Sixty"), (600, "SixHundred")):
        path = ROOT / "results" / "raw" / "e18" / f"contacts_L_{seconds}s.txt"
        fields: dict[str, float] = {}
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                for token in line.replace(":", " ").split():
                    if "=" in token:
                        key, _, value = token.partition("=")
                        try:
                            fields.setdefault(key, float(value))
                        except ValueError:
                            pass
        except OSError:
            problems.append(f"missing {path}")
        starts, ends = fields.get("contact_starts"), fields.get("contact_ends")
        contacts = fields.get("contacts")
        changes = starts + ends if starts is not None and ends is not None else None
        initial = contacts - starts if contacts is not None and starts is not None else None
        turnover = 100.0 * changes / initial if changes is not None and initial else None
        src = str(path.relative_to(ROOT))
        macro(f"topoChanges{word}", changes, "count", "1", src)
        macro(f"topoTurnover{word}", turnover, "percent", "1", src)
        macro(f"topoInitialContacts{word}", initial, "count", "1", src)
        md.append("| " + " | ".join((f"{seconds} s", _format_value(contacts, "count"),
            _format_value(starts, "count"), _format_value(ends, "count"),
            _format_value(fields.get("satellite_visible_set_changes"), "count"),
            _format_value(turnover, "percent"))) + " |")

    cpu_rows = [row for row in rows if extra(row).get("cpu_model")]
    cpu_models = sorted({str(extra(row)["cpu_model"]) for row in cpu_rows})
    cpu_model = cpu_models[0] if len(cpu_models) == 1 else None
    if len(cpu_models) > 1:
        problems.append(f"selected rows report multiple CPU models: {cpu_models}")
    macro("rebCpu", cpu_model, "text", f"{len(cpu_rows)} rows",
          _source_summary(cpu_rows, "selected rows have no extra.cpu_model"))

    def short_cpu(model: str | None) -> str | None:
        if not model:
            return None
        name = re.sub(r"\((R|TM)\)", "", model)
        name = re.sub(r"\s+CPU\b.*$", "", name).replace("Intel ", "").strip()
        return re.sub(r"\s+", " ", name)

    macro("rebCpuShort", short_cpu(cpu_model), "text", f"{len(cpu_rows)} rows", "short form of rebCpu")
    paper_cpu = None
    try:
        found = re.search(r"\\newcommand\{\\cpuModel\}\{([^}]*)\}",
                          (ROOT / "camera_ready" / "numbers.tex").read_text(encoding="utf-8"))
        paper_cpu = found.group(1) if found else None
    except OSError:
        pass
    if paper_cpu is None:
        problems.append("camera_ready/numbers.tex has no cpuModel")
    macro("paperCpuShort", short_cpu(paper_cpu), "text", "1", "short form of camera_ready/numbers.tex cpuModel")
    core_rows = [row for row in rows if _valid_number(extra(row).get("physical_cores")) is not None]
    core_values = sorted({int(extra(row)["physical_cores"]) for row in core_rows})
    cores = core_values[0] if len(core_values) == 1 else None
    if len(core_values) > 1:
        problems.append(f"selected rows report multiple physical core counts: {core_values}")
    macro("rebCores", cores, "count", f"{len(core_rows)} rows",
          _source_summary(core_rows, "selected rows have no extra.physical_cores"))

    md += ["", "## Interference outliers", "",
           "Selected Serial runs whose wall time exceeds their reference set's median by more "
           "than 15%. These runs are included in the timing summaries and speedup calculations.", ""]
    if outliers:
        md += ["| Experiment / host / config | Rep | Timestamp (UTC) | Wall (s) | Median (s) "
               "| Above median | Reference set | Source row |",
               "|---|---:|---|---:|---:|---:|---|---|", *outliers]
    else:
        md.append("No selected Serial run exceeds the threshold.")

    md += ["", "## E11 rows ignored by the ws2 selector", "",
           "E11 now selects the quieter ws2 rerun. Rows from the former ws3 cohort are excluded from every metric:"]
    if ignored_rows:
        for row in ignored_rows:
            config = (Path(str(row["config_file"])).stem if row.get("config_file")
                      else str(row.get("config_name", "unknown")))
            rep = extra(row).get("rep", "?")
            md.append(f"- ignored {row.get('hostname')}/{config} {row.get('engine')}/{row.get('sched')} "
                      f"T={row.get('threads')} rep={rep}: `{row.get('_source')}`")
    else:
        md.append("- No non-selected E11 rows are present in the local result directory.")
    md += ["", "## Macro audit", "",
           "Values below are the generated macro bodies; n records the rows or configs used. Source rows name experiment, host, config, and exact JSONL line ranges.",
           "", "| Macro | Value | n | Source rows |", "|---|---:|---|---|"]
    for record in macro_records:
        value = _format_value(record["value"], record["kind"])
        md.append(f"| `\\{record['name']}` | `{value}` | {record['n']} | {record['sources']} |")

    md += ["", "## Selection and data problems", ""]
    if problems:
        md.extend(f"- {problem}" for problem in problems)
    else:
        md.append("- None: all requested points are present, count invariance holds, and no repeated metric has range/mean above 10%.")
    md.append("")
    tex = make_macros(macro_records)
    figure_data = {"e10_speedup": e10_speedup, "e10_series": e10_series,
                   "count_groups": count_groups}
    return "\n".join(md), tex, figure_data, problems


def make_macros(records: list[dict]) -> str:
    lines = ["% Generated by analysis/rebuttal.py. Macro names contain letters only."]
    for record in records:
        name = record["name"]
        rendered = _format_value(record["value"], record["kind"])
        lines.append(f"\\newcommand{{\\{name}}}{{{rendered}}}")
    return "\n".join(lines) + "\n"


def make_scaling_figure(e10_series: dict[str, list[tuple[int, float]]], out: Path) -> None:
    setup_style()
    fig, axes = plt.subplots(3, 1, figsize=(3.33, 5.4), sharex=True)
    scenarios = (("S_memory", "C144"), ("M_memory", "C528"),
                 ("L_memory_15s", "C1584"))
    colors = (OKABE_ITO["blue"], OKABE_ITO["vermillion"], OKABE_ITO["green"])
    all_values = [1.0, 16.0]
    for ax, (config, label), color in zip(axes, scenarios, colors):
        values = sorted(e10_series.get(config, []))
        if values:
            x_values, y_values = zip(*values)
            ax.plot(x_values, y_values, color=color, marker="o", linewidth=1.2,
                    markersize=4, label=label)
            all_values.extend(y_values)
        else:
            ax.text(0.5, 0.5, "No selected data", ha="center", va="center",
                    transform=ax.transAxes)
        ax.plot([1, 16], [1, 16], color=OKABE_ITO["black"], linestyle="--",
                linewidth=0.9, label="Ideal")
        set_log_axes(ax)
        ax.set_xlim(0.8, 20)
        ax.text(0.02, 0.96, label + " memory", transform=ax.transAxes,
                ha="left", va="top", fontweight="bold")
        ax.set_ylabel("Speedup")
        ax.grid(True, which="both", color="#dddddd", linewidth=0.5)
    low = min(all_values) / 1.2
    high = max(all_values) * 1.2
    for ax in axes:
        ax.set_ylim(max(0.01, low), high)
    axes[-1].set_xlabel("Threads")
    handles, labels = axes[-1].get_legend_handles_labels()
    ideal = handles[-1]
    color_handles = []
    from matplotlib.lines import Line2D
    for (_config, label), color in zip(scenarios, colors):
        color_handles.append(Line2D([0], [0], color=color, marker="o", linewidth=1.2,
                                    markersize=4, label=label))
    color_handles.append(ideal)
    fig.legend(handles=color_handles, labels=[item.get_label() for item in color_handles],
               loc="upper center", ncol=2, frameon=False, bbox_to_anchor=(0.5, 1.0))
    fig.tight_layout(rect=(0.12, 0.02, 0.98, 0.93), h_pad=1.0)
    validate_figure(fig)
    fig.savefig(out / "fig_rebuttal_memory_scaling.pdf", format="pdf")
    plt.close(fig)


def generate(results: Path, out: Path, campaign_path: Path | None = None,
             root: Path = ROOT, experiment_spec: Path | None = None) -> list[str]:
    campaign_file = campaign_path or (ROOT / "analysis" / "campaign.json")
    spec_file = experiment_spec or (root / "experiments.yaml")
    campaign = _load_json(campaign_file)
    rows, selection_problems, ignored_rows = load_selected_rows(results, campaign_file)
    hosts = {name: str(selector.get("hostname", ""))
             for name, selector in campaign.get("experiments", {}).items()
             if isinstance(selector, dict)}
    expected = expected_points(root, spec_file)
    indexed, point_problems = index_points(rows, expected)
    md, tex, figure_data, problems = build_analysis(
        rows, indexed, expected, selection_problems + point_problems,
        ignored_rows=ignored_rows, hosts=hosts, root=root)
    out.mkdir(parents=True, exist_ok=True)
    (out / "REBUTTAL_NUMBERS.md").write_text(md, encoding="utf-8")
    (out / "numbers_rebuttal.tex").write_text(tex, encoding="utf-8")
    make_scaling_figure(figure_data["e10_series"], out)
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--out", type=Path, default=Path("paper_figs/rebuttal"))
    parser.add_argument("--campaign", type=Path, default=None)
    args = parser.parse_args(argv)
    problems = generate(args.results, args.out, args.campaign)
    print(f"Wrote rebuttal analysis to {args.out}.")
    print(f"Selected data problems: {len(problems)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
