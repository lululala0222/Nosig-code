"""Shared readers, statistics and visual style for the P8 output scripts."""

from __future__ import annotations

import csv
import gzip
import json
import math
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Callable, Iterable

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.text import Text
from matplotlib.ticker import FuncFormatter


OKABE_ITO = {
    "black": "#000000", "orange": "#E69F00", "sky": "#56B4E9",
    "green": "#009E73", "yellow": "#F0E442", "blue": "#0072B2",
    "vermillion": "#D55E00", "purple": "#CC79A7",
}
STORE_STYLE = {
    "orderfree": (OKABE_ITO["blue"], "o", "Order-free"),
    "central": (OKABE_ITO["vermillion"], "s", "Central"),
    "sharded": (OKABE_ITO["green"], "^", "Sharded"),
    "globallock": (OKABE_ITO["orange"], "D", "Global lock"),
    "serial": (OKABE_ITO["black"], "x", "Serial"),
}
PHASE_STYLE = {
    "event": OKABE_ITO["blue"], "lock": OKABE_ITO["vermillion"],
    "barrier": OKABE_ITO["orange"], "drain": OKABE_ITO["green"],
    "observe": OKABE_ITO["purple"], "sched": OKABE_ITO["sky"],
}
PHASES = ("event", "lock", "barrier", "drain", "observe", "sched")

EXPECTED_REPS = set(range(1, 6))
EXPECTED_SEEDS = set(range(1, 21))
CORE_CHECK_EXPERIMENTS = {"E3", "E4", "E5", "E7", "E8", "E9"}
_RUN_CACHE: dict[tuple[str, bool, str], list[dict]] = {}
_SELECTION_REPORT: dict[str, object] = {}
_PAIR_FIELDS = ("hostname", "git_hash", "compiler_flags", "config_hash",
                "seed", "mode", "obs")
ANALYSIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = ANALYSIS_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def setup_style() -> None:
    plt.rcParams.update({
        "font.family": "serif", "font.size": 8,
        "axes.labelsize": 8, "axes.titlesize": 8,
        "legend.fontsize": 8, "xtick.labelsize": 8, "ytick.labelsize": 8,
        "pdf.fonttype": 42, "ps.fonttype": 42,
        "axes.spines.top": False, "axes.spines.right": False,
        "figure.facecolor": "white", "savefig.bbox": None,
    })


class DataHygieneError(RuntimeError):
    pass


def campaign_path(results: Path, explicit: Path | None = None) -> Path:
    if explicit is not None:
        return explicit
    env_path = os.environ.get("NOSIG_CAMPAIGN")
    if env_path:
        return Path(env_path)
    local = results / "campaign.json"
    return local if local.is_file() else ANALYSIS_DIR / "campaign.json"


def load_campaign(results: Path, explicit: Path | None = None) -> dict:
    path = campaign_path(results, explicit)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DataHygieneError(f"cannot read campaign selection {path}: {exc}") from exc
    if data.get("schema") != 1 or not isinstance(data.get("experiments"), dict):
        raise DataHygieneError(f"invalid campaign selection schema in {path}")
    data["_path"] = str(path.resolve())
    return data


def _selected_by_campaign(row: dict, campaign: dict, experiment: str) -> bool:
    selector = campaign["experiments"].get(experiment)
    if not isinstance(selector, dict):
        return False
    host = selector.get("hostname")
    hashes = selector.get("git_hashes", [])
    if not isinstance(hashes, list):
        raise DataHygieneError(f"campaign git_hashes for {experiment} must be a list")
    if experiment == "E0" and "sequence_git_hashes" in selector:
        sequence_hashes = selector["sequence_git_hashes"]
        if not isinstance(sequence_hashes, list):
            raise DataHygieneError("campaign sequence_git_hashes for E0 must be a list")
        sequence_hash = str(extra(row).get("sequence_git_hash", ""))
        return ((host is None or str(row.get("hostname", "")) == str(host)) and any(
            sequence_hash.startswith(str(prefix)) for prefix in sequence_hashes if prefix
        ))
    git_hash = str(row.get("git_hash", ""))
    return (host is None or str(row.get("hostname", "")) == str(host)) and any(
        git_hash.startswith(str(prefix)) for prefix in hashes if prefix
    )


def _selected_point_key(row: dict) -> tuple:
    ex = row.get("extra") if isinstance(row.get("extra"), dict) else {}
    variant = ex.get("variant")
    if not variant:
        variant = "/".join(str(row.get(key, "")) for key in
                           ("engine", "store", "sched", "obs"))
    rep = ex.get("rep")
    if row.get("_experiment") == "MICIUS" and rep is None:
        # The standalone Micius validation predates the campaign driver.
        rep = 1
    required = (row.get("config_name"), variant, row.get("threads"), row.get("seed"), rep)
    if any(value in (None, "") for value in required):
        raise DataHygieneError(f"selected result row is missing point identity: {row.get('_source')}")
    # The config hash covers the horizon: E14 runs the same config name at 15 s and 60 s.
    return (row.get("_experiment"), *required, row.get("config_hash"))


def selection_report() -> dict:
    return _SELECTION_REPORT


def load_runs(results: Path, experiments: set[str] | None = None,
              strict: bool | None = None, campaign: Path | None = None) -> list[dict]:
    """Load only rows selected by the campaign manifest; reject selected duplicates."""
    if strict is None:
        strict = os.environ.get("NOSIG_ANALYSIS_STRICT") == "1"
    selection = load_campaign(results, campaign)
    cache_key = (str(results.resolve()), bool(strict), selection["_path"])
    if cache_key in _RUN_CACHE:
        all_rows = _RUN_CACHE[cache_key]
        return [r for r in all_rows if experiments is None or r["_experiment"] in experiments]
    root = results / "raw"
    rows: list[dict] = []
    ignored: Counter[str] = Counter()
    invalid: Counter[str] = Counter()
    ignored_by_experiment: Counter[str] = Counter()
    selected_by_experiment: Counter[str] = Counter()
    selected_sources: dict[tuple, list[str]] = {}
    if not root.exists():
        _SELECTION_REPORT.clear()
        _SELECTION_REPORT.update({"manifest": selection,
                                  "selected_by_experiment": {},
                                  "ignored_by_experiment": {},
                                  "ignored_rows": {}, "invalid_rows": {}})
        return rows
    for path in sorted(root.rglob("*.jsonl")):
        with path.open(encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, 1):
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as exc:
                    invalid["invalid JSON"] += 1
                    print(f"warning: invalid JSON at {path}:{lineno}: {exc}", file=sys.stderr)
                    continue
                if not isinstance(row, dict):
                    invalid["not an object"] += 1
                    print(f"warning: result line is not an object at {path}:{lineno}", file=sys.stderr)
                    continue
                extra = row.get("extra") if isinstance(row.get("extra"), dict) else {}
                exp = extra.get("experiment", path.parent.name.upper())
                row["_experiment"] = str(exp).upper()
                row["_source"] = f"{path}:{lineno}"
                if not _selected_by_campaign(row, selection, row["_experiment"]):
                    ignored[f"{row['_experiment']} {row.get('hostname')} {row.get('git_hash')}"] += 1
                    ignored_by_experiment[row["_experiment"]] += 1
                    continue
                if row["_experiment"] in CORE_CHECK_EXPERIMENTS:
                    expected_cores = selection.get("physical_cores")
                    recorded_cores = extra.get("physical_cores")
                    try:
                        expected_n = int(expected_cores)
                        recorded_n = int(recorded_cores)
                    except (TypeError, ValueError) as exc:
                        raise DataHygieneError(
                            f"missing or invalid physical_cores at {row['_source']}: "
                            f"expected {expected_cores!r}, recorded {recorded_cores!r}") from exc
                    if recorded_n != expected_n:
                        raise DataHygieneError(
                            f"physical_cores mismatch at {row['_source']}: campaign has "
                            f"{expected_n}, row records {recorded_n}")
                reasons = []
                if row.get("git_dirty") is True:
                    reasons.append("git_dirty=true")
                if row.get("build_type") != "Release":
                    reasons.append(f"build_type != Release ({row.get('build_type')!r})")
                if reasons:
                    for reason in reasons:
                        invalid[reason] += 1
                    print(f"warning: selected row at {path}:{lineno}: {'; '.join(reasons)}",
                          file=sys.stderr)
                    if strict:
                        raise DataHygieneError(f"selected row violates build hygiene: {path}:{lineno}")
                    continue
                point_key = _selected_point_key(row)
                selected_sources.setdefault(point_key, []).append(row["_source"])
                selected_by_experiment[row["_experiment"]] += 1
                rows.append(row)
    duplicates = [(key, sources) for key, sources in selected_sources.items() if len(sources) > 1]
    if duplicates:
        details = "; ".join(f"{key}: {', '.join(sources)}" for key, sources in duplicates[:10])
        raise DataHygieneError(f"duplicate selected point(s) ({len(duplicates)} keys): {details}")
    _SELECTION_REPORT.clear()
    _SELECTION_REPORT.update({
        "manifest": selection,
        "selected_by_experiment": dict(selected_by_experiment),
        "ignored_by_experiment": dict(ignored_by_experiment),
        "ignored_rows": dict(ignored),
        "invalid_rows": dict(invalid),
    })
    if ignored:
        summary = ", ".join(f"{key}: {count}" for key, count in sorted(ignored.items()))
        print(f"campaign selection ignored {sum(ignored.values())} rows ({summary})", file=sys.stderr)
    if invalid and strict:
        summary = ", ".join(f"{reason}: {count}" for reason, count in sorted(invalid.items()))
        raise DataHygieneError(f"selected result rows violate build hygiene: {summary}")
    _RUN_CACHE[cache_key] = rows
    return [r for r in rows if experiments is None or r["_experiment"] in experiments]


def selected_product_manifest(results: Path, experiment: str, manifest_path: Path | None = None) -> dict | None:
    """Return a product manifest only when its host/build belongs to the selected cohort."""
    selection = load_campaign(results)
    selector = selection["experiments"].get(experiment, {})
    if manifest_path is None:
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"warning: missing or invalid {experiment} product manifest {manifest_path.name}: {exc}",
              file=sys.stderr)
        return None
    hashes = selector.get("git_hashes", [])
    ok = (manifest.get("experiment") == experiment
          and manifest.get("processed_host") == selector.get("hostname")
          and any(str(manifest.get("git_hash", "")).startswith(str(h)) for h in hashes))
    result_line = manifest.get("result_line") or {}
    ok = ok and (result_line.get("hostname") == selector.get("hostname")
                 and any(str(result_line.get("git_hash", "")).startswith(str(h)) for h in hashes))
    if not ok:
        print(f"warning: {experiment} products {manifest_path.name} do not match selected host/build",
              file=sys.stderr)
        return None
    return manifest


def expected_points(results: Path, spec_path: Path | None = None) -> dict[str, set[tuple]]:
    """Expand the tracked experiment spec using the selected timing host's core count."""
    spec_path = spec_path or Path(os.environ.get("NOSIG_EXPERIMENTS_SPEC", "experiments.yaml"))
    if not spec_path.is_absolute():
        spec_path = Path(__file__).resolve().parents[1] / spec_path
    try:
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        from scripts.exp import expand_points
        cores = int(load_campaign(results)["physical_cores"])
        points = expand_points(spec, cores)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise DataHygieneError(f"cannot expand experiment expectations from {spec_path}: {exc}") from exc
    expected: dict[str, set[tuple]] = {name: set() for name in spec.get("experiments", {})}
    for point in points:
        cfg_path = Path(__file__).resolve().parents[1] / point.config
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            config_name = str(cfg.get("name", cfg_path.stem))
        except (OSError, json.JSONDecodeError) as exc:
            raise DataHygieneError(f"cannot read expected config {cfg_path}: {exc}") from exc
        expected.setdefault(point.experiment, set()).add(
            (config_name, point.variant, int(point.threads), int(point.seed), int(point.rep)))
    return expected


def point_completeness(results: Path, experiment: str,
                       rows: list[dict] | None = None) -> tuple[int, int, list[tuple]]:
    all_rows = load_runs(results) if rows is None else rows
    expected = expected_points(results).get(experiment, set())
    present = set()
    for row in all_rows:
        if row.get("_experiment") != experiment:
            continue
        key = _selected_point_key(row)
        present.add((key[1], key[2], int(key[3]), int(key[4]), int(key[5])))
    missing = sorted(expected - present, key=str)
    return len(expected), len(expected & present), missing


def completeness_label(results: Path, experiments: Iterable[str]) -> str:
    pieces = []
    for experiment in experiments:
        expected, present, _missing = point_completeness(results, experiment)
        if expected and present < expected:
            pieces.append(f"{experiment} {present}/{expected}")
    return ", ".join(pieces)


def annotate_output(fig, results: Path, experiments: Iterable[str],
                    extra_partial: bool = False) -> None:
    campaign = load_campaign(results)
    label = str(campaign.get("label", ""))
    if "SUPERSEDED" in label.upper():
        fig.text(0.5, 0.985, label, ha="center", va="top", fontsize=8,
                 color=OKABE_ITO["vermillion"], fontweight="bold")
    missing = completeness_label(results, experiments)
    if missing or extra_partial:
        message = "PARTIAL" + (f": {missing}" if missing else ": trace products incomplete")
        fig.text(0.5, 0.01, message, ha="center", va="bottom", fontsize=8,
                 color=OKABE_ITO["vermillion"], fontweight="bold")
    validate_figure(fig)


def validate_figure(fig, minimum_font_size: float = 8.0) -> None:
    """Check the actual Figure dimensions and rendered Text artist sizes."""
    width = float(fig.get_size_inches()[0])
    if min(abs(width - 3.33), abs(width - 7.0)) > 0.02:
        raise DataHygieneError(
            f"figure width {width:.3f} in is not 3.33 or 7.00 in")
    fig.canvas.draw()
    undersized = [(artist.get_text(), float(artist.get_fontsize()))
                  for artist in fig.findobj(match=Text)
                  if artist.get_text() and float(artist.get_fontsize()) < minimum_font_size]
    if undersized:
        text, size = undersized[0]
        raise DataHygieneError(
            f"figure text is {size:g} pt (< {minimum_font_size:g} pt): {text[:80]!r}")


def manager_budget_info(rows: list[dict], experiment: str, store: str,
                        core_budget: int) -> dict:
    """Derive manager and max-worker counts from recorded selected rows only."""
    candidates = [row for row in rows if row.get("_experiment") == experiment
                  and row.get("engine") == "parallel" and row.get("store") == store]
    issues: list[str] = []
    if not candidates:
        return {"manager_threads": None, "max_workers": None,
                "issues": [f"{experiment}/{store}: no selected parallel rows"]}
    managers = set()
    workers_at_budget = set()
    for row in candidates:
        source = row.get("_source", "<row>")
        raw_manager = extra(row).get("manager_threads")
        if raw_manager is None:
            issues.append(f"{experiment}/{store}: manager_threads missing at {source}")
            continue
        try:
            manager_n = int(raw_manager)
            workers = int(row["threads"])
        except (KeyError, TypeError, ValueError) as exc:
            raise DataHygieneError(
                f"invalid manager/thread count at {source}: "
                f"manager_threads={raw_manager!r}, threads={row.get('threads')!r}") from exc
        if manager_n < 0 or workers < 1:
            raise DataHygieneError(
                f"invalid manager/thread count at {source}: "
                f"manager_threads={manager_n}, threads={workers}")
        managers.add(manager_n)
        if workers + manager_n == core_budget:
            workers_at_budget.add(workers)
    if len(managers) != 1:
        issues.append(f"{experiment}/{store}: manager_threads is missing or inconsistent")
        manager_value = None
    else:
        manager_value = next(iter(managers))
    if len(workers_at_budget) != 1:
        issues.append(f"{experiment}/{store}: no unique observed worker count at "
                      f"{core_budget} total cores")
        max_workers = None
    else:
        max_workers = next(iter(workers_at_budget))
    if issues:
        return {"manager_threads": manager_value, "max_workers": None, "issues": issues}
    return {"manager_threads": manager_value, "max_workers": max_workers, "issues": []}


def experiment_repetitions(experiment: str,
                           experiments_spec: Path | None = None) -> int:
    root = Path(__file__).resolve().parents[1]
    spec_path = experiments_spec or root / "experiments.yaml"
    try:
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        exp_spec = spec["experiments"][experiment]
        repetitions = int(exp_spec["repetitions"])
        if repetitions < 1:
            raise ValueError("repetitions must be positive")
        return repetitions
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise DataHygieneError(
            f"cannot derive repetition count for {experiment} from {spec_path}: {exc}") from exc


def timing_metadata_note(rows: list[dict], experiment: str,
                         experiments_spec: Path | None = None) -> str:
    """Return C1584 horizon and repetition coverage derived from configs and rows."""
    root = Path(__file__).resolve().parents[1]
    spec_path = experiments_spec or root / "experiments.yaml"
    try:
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        exp_spec = spec["experiments"][experiment]
        configured_repetitions = experiment_repetitions(experiment, spec_path)
        configured_horizons = set()
        for config_path in exp_spec["configs"]:
            config = json.loads((root / config_path).read_text(encoding="utf-8"))
            if str(config.get("name", "")).startswith("L_"):
                configured_horizons.add(float(config["sim_time_s"]))
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise DataHygieneError(
            f"cannot derive {experiment} timing note from {spec_path}: {exc}") from exc

    selected = [row for row in rows if row.get("_experiment") == experiment
                and str(row.get("config_name", "")).startswith("L_")]
    horizons = set()
    rep_groups: dict[tuple, set[int]] = {}
    for row in selected:
        source = row.get("_source", "<row>")
        try:
            horizon = float(row["sim_time_s"])
            rep = int(extra(row)["rep"])
        except (KeyError, TypeError, ValueError) as exc:
            raise DataHygieneError(
                f"malformed {experiment} C1584 timing row at {source}") from exc
        if not math.isfinite(horizon) or horizon <= 0 or rep < 1:
            raise DataHygieneError(
                f"malformed {experiment} C1584 timing row at {source}")
        horizons.add(horizon)
        point = (row.get("config_name"), row.get("mode"), row.get("engine"),
                 row.get("store"), row.get("sched"), row.get("threads"))
        rep_groups.setdefault(point, set()).add(rep)

    def show(values: set[float]) -> str:
        return ", ".join(f"{value:g}" for value in sorted(values))

    horizon_note = (f"{show(horizons)} s selected" if horizons else
                    f"{show(configured_horizons)} s configured")
    if horizons and configured_horizons and horizons != configured_horizons:
        horizon_note += f" (configs specify {show(configured_horizons)} s)"
    if rep_groups:
        counts = [len(reps) for reps in rep_groups.values()]
        range_text = (f"{min(counts)}/{configured_repetitions}" if min(counts) == max(counts)
                      else f"{min(counts)}–{max(counts)}/{configured_repetitions}")
        coverage = (f"{range_text} repetitions observed across selected points "
                    f"({configured_repetitions} configured)")
    else:
        coverage = f"{configured_repetitions} repetitions configured"
    return f"C1584 timing horizon: {horizon_note}; {coverage}."


def speedup_point(rows: list[dict], *, experiment: str, config_name: str, mode: str,
                  store: str, sched: str, threads: int) -> dict:
    """Speedup samples using the same-cohort serial mean as a fixed numerator."""
    candidates = [row for row in rows if row.get("_experiment") == experiment
                  and row.get("config_name") == config_name and row.get("mode") == mode
                  and row.get("obs") == "deferred"]
    serial = [row for row in candidates if row.get("engine") == "serial"]
    parallel_candidates = [row for row in candidates if row.get("engine") == "parallel"
                           and row.get("store") == store and row.get("sched") == sched]

    def parse_int(row: dict, field: str, value, minimum: int = 1) -> int:
        try:
            result = int(value)
        except (TypeError, ValueError) as exc:
            raise DataHygieneError(
                f"malformed speedup row at {row.get('_source', '<row>')}: "
                f"{field}={value!r}") from exc
        if result < minimum:
            raise DataHygieneError(
                f"malformed speedup row at {row.get('_source', '<row>')}: "
                f"{field}={result} must be >= {minimum}")
        return result

    def validate(row: dict) -> None:
        source = row.get("_source", "<row>")
        required = ("hostname", "git_hash", "compiler_flags", "config_hash",
                    "seed", "mode", "obs")
        missing = [field for field in required if row.get(field) in (None, "")]
        if missing:
            raise DataHygieneError(
                f"malformed speedup row at {source}: missing {', '.join(missing)}")
        parse_int(row, "seed", row.get("seed"))
        parse_int(row, "threads", row.get("threads"))
        parse_int(row, "rep", extra(row).get("rep"))
        for field in ("sim_time_s", "wall_s"):
            try:
                value = float(row[field])
            except (KeyError, TypeError, ValueError) as exc:
                raise DataHygieneError(
                    f"malformed speedup row at {source}: {field}={row.get(field)!r}") from exc
            if not math.isfinite(value) or value <= 0:
                raise DataHygieneError(
                    f"malformed speedup row at {source}: {field}={value!r} must be finite and positive")

    for row in serial + parallel_candidates:
        validate(row)
    parallel = [row for row in parallel_candidates
                if int(row["threads"]) == int(threads)]

    def identity(row: dict) -> tuple:
        return (row.get("hostname"), row.get("git_hash"), row.get("compiler_flags"),
                row.get("config_hash"), float(row.get("sim_time_s", 0.0)),
                row.get("seed"), row.get("mode"), row.get("obs"))

    serial_groups: dict[tuple, list[dict]] = {}
    for row in serial:
        serial_groups.setdefault(identity(row), []).append(row)
    if not parallel:
        return {"samples": {}, "serial_mean": None, "partial": True, "reason": "no parallel rows"}
    parallel_identities = {identity(row) for row in parallel}
    if len(serial_groups) != 1 or len(parallel_identities) != 1:
        return {"samples": {}, "serial_mean": None, "partial": True,
                "reason": "mixed config, horizon, host, build, or seed identities"}
    serial_identity = next(iter(serial_groups))
    if parallel_identities != {serial_identity}:
        return {"samples": {}, "serial_mean": None, "partial": True,
                "reason": "parallel rows lack matching serial cohort"}
    serial_rows = serial_groups[serial_identity]
    serial_reps = [int(extra(row)["rep"]) for row in serial_rows]
    if len(set(serial_reps)) != len(serial_rows):
        duplicate = next(row for row in serial_rows if serial_reps.count(int(extra(row)["rep"])) > 1)
        raise DataHygieneError(
            f"duplicate serial speedup repetition at {duplicate.get('_source', '<row>')}")
    serial_walls = [float(row["wall_s"]) for row in serial_rows]
    if not serial_walls:
        return {"samples": {}, "serial_mean": None, "partial": True,
                "reason": "no serial repetitions"}
    serial_mean = sum(serial_walls) / len(serial_walls)
    samples = {}
    parallel_walls = {}
    for row in parallel:
        rep = int(extra(row).get("rep", 0))
        wall = float(row["wall_s"])
        if rep in samples:
            raise DataHygieneError(
                f"duplicate parallel speedup repetition at {row.get('_source', '<row>')}")
        parallel_walls[rep] = wall
        samples[rep] = serial_mean / wall
    serial_missing = sorted(EXPECTED_REPS - set(serial_reps))
    parallel_missing = sorted(EXPECTED_REPS - set(samples))
    reason_parts = []
    if serial_missing:
        reason_parts.append(f"Serial repetitions missing {serial_missing}")
    if parallel_missing:
        reason_parts.append(f"parallel repetitions missing {parallel_missing}")
    return {"samples": samples, "serial_mean": serial_mean,
            "parallel_mean": sum(parallel_walls.values()) / len(parallel_walls),
            "parallel_walls": parallel_walls,
            "partial": set(samples) != EXPECTED_REPS or set(serial_reps) != EXPECTED_REPS,
            "reason": "; ".join(reason_parts),
            "serial_repetitions": sorted(serial_reps)}


def speedup_stats(point: dict) -> dict:
    values = list(point.get("samples", {}).values())
    if not values:
        return {"n": 0, "mean": None, "estimate": None, "median": None, "min": None, "max": None}
    ordered = sorted(values)
    middle = len(ordered) // 2
    median = (ordered[middle] if len(ordered) % 2 else
              (ordered[middle - 1] + ordered[middle]) / 2)
    mean_ratio = sum(values) / len(values)
    estimate = (point["serial_mean"] / point["parallel_mean"]
                if "parallel_mean" in point else mean_ratio)
    return {"n": len(values), "mean": mean_ratio, "estimate": estimate, "median": median,
            "min": ordered[0], "max": ordered[-1]}


def selected_trace_summary(results: Path, experiment: str, stem: str) -> tuple[dict | None, dict | None]:
    """Read summary/manifest products after checking their campaign identity."""
    base = results / "analysis" / stem
    manifest_path = base.with_name(base.name.replace("_summary.json", "_manifest.json"))
    manifest = selected_product_manifest(results, experiment, manifest_path)
    if manifest is None:
        return None, None
    try:
        summary = json.loads(base.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"warning: missing or invalid trace summary {base.name}: {exc}", file=sys.stderr)
        return None, manifest
    if summary.get("trace_complete") is not True:
        print(f"warning: incomplete trace summary {base.name}", file=sys.stderr)
    return summary, manifest


def load_csv(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def paper_scenario(config_name: str) -> str | None:
    match = re.search(r"(?:^|_)([SML])(?:_|$)", config_name)
    if not match:
        match = re.match(r"([SML])", config_name)
    if not match:
        return None
    return {"S": "C144", "M": "C528", "L": "C1584"}[match.group(1)]


def config_base(config_name: str) -> str:
    if config_name.startswith("E7_"):
        return "M_direct"
    if config_name.startswith("E9_M_memory_"):
        return "M_memory"
    if config_name.startswith("E9_micro_race_"):
        return "micro_race"
    return config_name


def variant_key(row: dict) -> str:
    return "/".join(str(row.get(key, "")) for key in ("engine", "store", "sched", "obs"))


def extra(row: dict) -> dict:
    return row.get("extra") if isinstance(row.get("extra"), dict) else {}


def number(value, digits: int = 2) -> str:
    if value is None or not math.isfinite(float(value)):
        return r"\PH{TBD}"
    return f"{float(value):.{digits}f}"


def latex_escape(value: str) -> str:
    value = str(value)
    for old, new in (("\\", r"\textbackslash{}"), ("_", r"\_"),
                     ("%", r"\%"), ("&", r"\&"), ("#", r"\#")):
        value = value.replace(old, new)
    return value


def mean_ci(values: Iterable[float]) -> tuple[float, float] | None:
    values = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    if len(values) < 2:
        return None
    mean = sum(values) / len(values)
    variance = sum((v - mean) ** 2 for v in values) / (len(values) - 1)
    from scipy.stats import t
    critical = float(t.ppf(0.975, len(values) - 1))
    half = critical * math.sqrt(variance / len(values))
    return mean, half


def ci_text(values: Iterable[float], digits: int = 2, *, omit_rounded_zero: bool = False) -> str:
    result = mean_ci(values)
    if result is None:
        return r"\PH{TBD}"
    mean, half = result
    center = f"{mean:.{digits}f}"
    width = f"{half:.{digits}f}"
    if omit_rounded_zero and float(width) == 0:
        return center
    return f"{center} $\\pm$ {width}"


def ci_error(values: Iterable[float]) -> tuple[float, float] | None:
    result = mean_ci(values)
    return None if result is None else (result[0], result[1])


def output_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def no_data(ax, message: str = "No data") -> None:
    ax.text(0.5, 0.5, message, ha="center", va="center", transform=ax.transAxes)
    ax.set_xticks([])
    ax.set_yticks([])


def set_log_axes(ax) -> None:
    ax.set_xscale("log", base=2)
    ax.set_yscale("log")
    # Avoid mathtext exponents (their rendered superscripts are below 8 pt).
    plain = FuncFormatter(lambda value, _position: f"{value:g}")
    ax.xaxis.set_major_formatter(plain)
    ax.yaxis.set_major_formatter(plain)


def counts_value(row: dict):
    return (row.get("metrics") or {}).get("counts")


def counts_match(left: dict, right: dict) -> bool:
    """Compare invariant counts, allowing naive_reads to be absent on one side."""
    left_counts = counts_value(left)
    right_counts = counts_value(right)
    if not isinstance(left_counts, dict) or not isinstance(right_counts, dict):
        return False
    left_counts = dict(left_counts)
    right_counts = dict(right_counts)
    if "naive_reads" not in left_counts or "naive_reads" not in right_counts:
        left_counts.pop("naive_reads", None)
        right_counts.pop("naive_reads", None)
    return left_counts == right_counts


def outcome_value(row: dict, key: str):
    return ((row.get("metrics") or {}).get("outcomes") or {}).get(key)


def derived_value(row: dict, key: str):
    return ((row.get("metrics") or {}).get("derived") or {}).get(key)


def raw_output_rows(results: Path, experiment: str) -> list[dict]:
    return load_runs(results, {experiment})


def row_pair_key(row: dict) -> tuple | None:
    """Exact serial/parallel identity; never pair across host or build."""
    ex = extra(row)
    values = [row.get(field) for field in _PAIR_FIELDS]
    values.extend((ex.get("rep"),))
    if any(value is None or value == "" for value in values):
        return None
    return tuple(values)


def paired_rows(rows: list[dict], *, parallel_predicate: Callable[[dict], bool],
                serial_predicate: Callable[[dict], bool], label: str) -> list[tuple[dict, dict]]:
    """Return unique (serial, parallel) pairs and report duplicates/orphans."""
    serial_groups: dict[tuple, list[dict]] = {}
    for row in rows:
        if not serial_predicate(row):
            continue
        key = row_pair_key(row)
        if key is None:
            print(f"warning: {label}: serial row missing pairing identity at {row.get('_source', '<row>')}",
                  file=sys.stderr)
            continue
        serial_groups.setdefault(key, []).append(row)

    serial = {}
    for key, group in serial_groups.items():
        if len(group) != 1:
            where = ", ".join(str(row.get("_source", "<row>")) for row in group)
            print(f"warning: {label}: duplicate serial pairing key ({where}); excluding it",
                  file=sys.stderr)
        else:
            serial[key] = group[0]

    parallel_groups: dict[tuple, list[dict]] = {}
    parallel_base_keys: dict[tuple, tuple] = {}
    for row in rows:
        if not parallel_predicate(row):
            continue
        key = row_pair_key(row)
        if key is None:
            print(f"warning: {label}: parallel row missing pairing identity at {row.get('_source', '<row>')}",
                  file=sys.stderr)
            continue
        point_key = key + (row.get("engine"), row.get("store"), row.get("sched"),
                           row.get("threads"))
        parallel_base_keys[point_key] = key
        parallel_groups.setdefault(point_key, []).append(row)

    pairs = []
    for key, group in parallel_groups.items():
        if len(group) != 1:
            where = ", ".join(str(row.get("_source", "<row>")) for row in group)
            print(f"warning: {label}: duplicate parallel pairing key ({where}); excluding it",
                  file=sys.stderr)
            continue
        base_key = parallel_base_keys[key]
        if base_key not in serial:
            row = group[0]
            print(f"warning: {label}: parallel row without serial partner at {row.get('_source', '<row>')} "
                  f"(host/git/build/config/seed/rep/mode/obs key {base_key})", file=sys.stderr)
            continue
        pairs.append((serial[base_key], group[0]))
    return pairs


def e9_bias_statistics(rows: list[dict], max_threads: int, *,
                       emit_warnings: bool = True) -> dict[tuple[str, int, str], dict]:
    """Paired E9 race effects and read-time offsets, keyed by scenario/tau/metric."""
    output: dict[tuple[str, int, str], dict] = {}
    for scenario in ("micro_race", "M_memory"):
        for cutoff in (10, 20, 50, 100, 200):
            config_name = f"E9_{scenario}_tau{cutoff}"
            config_rows = [row for row in rows if row.get("_experiment") == "E9"
                           and row.get("config_name") == config_name]
            for obs in ("naive", "deferred"):
                obs_rows = [row for row in config_rows if row.get("obs") == obs]
                pairs = paired_rows(
                    obs_rows,
                    parallel_predicate=lambda row: row.get("engine") == "parallel"
                    and row.get("store") == "orderfree" and row.get("sched") == "dynamic"
                    and max_threads > 0 and int(row.get("threads", 0)) == max_threads,
                    serial_predicate=lambda row: row.get("engine") == "serial",
                    label=f"E9 {scenario} {obs} tau={cutoff}",
                )
                race_name = "race_naive" if obs == "naive" else "race_deferred"
                metrics: dict[str, dict[int, float]] = {race_name: {}}
                if obs == "naive":
                    metrics["offset_serial"] = {}
                    metrics["offset_parallel"] = {}
                duplicates: set[str] = set()
                for serial_row, parallel_row in pairs:
                    try:
                        seed = int(parallel_row["seed"])
                        race_metric = ("fidelity_naive_mean" if obs == "naive"
                                       else "fidelity_deferred_mean")
                        parallel_value = float(outcome_value(parallel_row, race_metric))
                        serial_value = float(outcome_value(serial_row, race_metric))
                    except (KeyError, TypeError, ValueError):
                        continue
                    if seed in metrics[race_name]:
                        duplicates.add(race_name)
                    else:
                        metrics[race_name][seed] = parallel_value - serial_value

                if obs == "naive":
                    for metric_name, engine in (("offset_serial", "serial"),
                                                ("offset_parallel", "parallel")):
                        offset_rows = [row for row in obs_rows if row.get("engine") == engine
                                       and (engine != "parallel" or
                                            (row.get("store") == "orderfree"
                                             and row.get("sched") == "dynamic"
                                             and max_threads > 0
                                             and int(row.get("threads", 0)) == max_threads))]
                        for offset_row in offset_rows:
                            try:
                                seed = int(offset_row["seed"])
                                offset = (float(outcome_value(offset_row, "fidelity_naive_mean"))
                                          - float(outcome_value(offset_row, "fidelity_deferred_mean")))
                            except (KeyError, TypeError, ValueError):
                                continue
                            if seed in metrics[metric_name]:
                                duplicates.add(metric_name)
                            else:
                                metrics[metric_name][seed] = offset

                for metric_name, samples_by_seed in metrics.items():
                    samples = [samples_by_seed[seed] for seed in sorted(samples_by_seed)]
                    interval = mean_ci(samples)
                    complete = set(samples_by_seed) == EXPECTED_SEEDS and metric_name not in duplicates
                    if not complete and emit_warnings:
                        print(f"warning: E9 {scenario} {metric_name} tau={cutoff}: "
                              f"have {len(samples_by_seed)}/{len(EXPECTED_SEEDS)} paired seeds",
                              file=sys.stderr)
                    output[(scenario, cutoff, metric_name)] = {
                        "mean": (sum(samples) / len(samples)) if samples else None,
                        "ci": interval[1] if interval else None,
                        "n": len(samples_by_seed),
                        "partial": not complete,
                    }
    return output


def unique_run_rows(rows: list[dict], label: str) -> list[dict]:
    groups: dict[tuple, list[dict]] = {}
    for row in rows:
        key = row_pair_key(row)
        if key is None:
            print(f"warning: {label}: row missing identity at {row.get('_source', '<row>')}",
                  file=sys.stderr)
            continue
        full_key = key + (row.get("_experiment"), row.get("engine"), row.get("store"),
                          row.get("sched"), row.get("threads"))
        groups.setdefault(full_key, []).append(row)
    output = []
    for key, group in groups.items():
        if len(group) > 1:
            where = ", ".join(str(row.get("_source", "<row>")) for row in group)
            print(f"warning: {label}: duplicate run key ({where}); excluding it", file=sys.stderr)
        else:
            output.append(group[0])
    return output


def repetition_incomplete(label: str, observed: Iterable[int], expected: set[int] = EXPECTED_REPS,
                          *, warn: bool = True) -> bool:
    observed_values = list(observed)
    actual = set(observed_values)
    duplicate_count = len(observed_values) - len(actual)
    missing = sorted(expected - actual)
    extra_values = sorted(actual - expected)
    if missing or extra_values or duplicate_count:
        if warn:
            print(f"warning: incomplete repetitions for {label}: have {len(actual)}/{len(expected)}, "
                  f"missing={missing[:8]}{('...' if len(missing) > 8 else '')}, "
                  f"duplicate observations={duplicate_count}", file=sys.stderr)
        return True
    return False
