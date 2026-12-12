#!/usr/bin/env python3
"""Standard-library experiment driver; safe to run with python3 on lab servers."""

from __future__ import annotations

import argparse
import csv
import fcntl
import gzip
import hashlib
import itertools
import json
import math
import os
import platform
import re
import signal
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SPEC = ROOT / "experiments.yaml"


@dataclass(frozen=True)
class Point:
    experiment: str
    config: str
    engine: str
    store: str
    sched: str
    obs: str
    threads: int
    seed: int
    rep: int
    trace: bool

    @property
    def variant(self) -> str:
        return f"{self.engine}/{self.store}/{self.sched}/{self.obs}"


class CampaignInterrupted(BaseException):
    """Raised by temporary signal handlers so normal cleanup finally blocks run."""


class TraceWatchdogError(RuntimeError):
    pass


def _interruptible(function):
    """Install cleanup-friendly handlers for CLI and direct API callers."""
    def wrapped(*args, **kwargs):
        previous = {}

        def interrupt(signum, _frame):
            name = signal.Signals(signum).name
            raise CampaignInterrupted(f"received {name}; aborting traced work")

        try:
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                previous[sig] = signal.getsignal(sig)
                signal.signal(sig, interrupt)
            return function(*args, **kwargs)
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
    wrapped.__name__ = function.__name__
    wrapped.__doc__ = function.__doc__
    return wrapped


def read_spec(path: Path = DEFAULT_SPEC) -> dict:
    # JSON is a strict subset of YAML 1.2, allowing standard-library parsing on servers.
    spec = json.loads(path.read_text(encoding="utf-8"))
    validate_spec(spec)
    return spec


def validate_spec(spec: dict) -> None:
    """Reject experiment grids that would create redundant or unbounded traces."""
    for name, entry in spec.get("experiments", {}).items():
        repetitions = int(entry.get("repetitions", 1))
        if repetitions < 1:
            raise ValueError(f"{name} repetitions must be positive")
        if entry.get("trace", False) and repetitions > 1:
            raise ValueError(
                f"{name} has trace=true with repetitions={repetitions}; traced points must run once"
            )


def physical_cores(host: str | None = None) -> int:
    command = ["lscpu", "-p=CPU,CORE,SOCKET,ONLINE"]
    if host:
        command = ["ssh", "-F", str(Path.home() / ".ssh" / "config"),
                   "-o", "BatchMode=yes", "--", host, shlex.join(command)]
    out = subprocess.run(
        command,
        check=True, capture_output=True, text=True,
    ).stdout
    keys: set[tuple[str, str]] = set()
    # Locally, count only cores this process may run on (taskset limits a shared host).
    allowed = None if host else os.sched_getaffinity(0)
    for line in out.splitlines():
        if not line or line.startswith("#"):
            continue
        fields = line.split(",")
        if len(fields) < 3 or (len(fields) >= 4 and fields[3] == "N"):
            continue
        if allowed is not None and int(fields[0]) not in allowed:
            continue
        keys.add((fields[2], fields[1]))
    if not keys:
        raise RuntimeError("lscpu -p reported no online physical cores")
    return len(keys)


def cpu_model() -> str:
    try:
        out = subprocess.run(["lscpu"], check=True, capture_output=True, text=True).stdout
        for line in out.splitlines():
            if line.startswith("Model name:"):
                return line.split(":", 1)[1].strip()
    except (OSError, subprocess.CalledProcessError):
        pass
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


# Idle thresholds. The defaults describe a dedicated measurement host; --shared-host-limits
# relaxes them for shared multi-socket workstations, where the campaign uses a small fraction
# of the cores and other users' load is recorded with every idle check.
IDLE_LIMITS = {"load": 0.5, "external_cores": 0.5, "external_process_percent": 5.0}


def check_idle(campaign_pids: set[int] | None = None) -> tuple[bool, str]:
    """Campaign gate: load average is checked only at startup and after waits."""
    try:
        load1 = os.getloadavg()[0]
    except (AttributeError, OSError):
        return False, "cannot read 1-minute load average"
    limit = IDLE_LIMITS["load"]
    if load1 < limit:
        return True, f"1-minute load average {load1:.2f} is below {limit:.2f}"
    return False, f"1-minute load average {load1:.2f} is not below {limit:.2f}"


def read_proc_cpu_snapshot(proc_root: Path = Path("/proc")) -> dict[int, tuple[int | None, int, int]]:
    """Return pid -> (real uid, start ticks, process CPU ticks) from procfs."""
    snapshot = {}
    try:
        entries = list(proc_root.iterdir())
    except OSError as exc:
        raise RuntimeError(f"cannot read {proc_root}: {exc}") from exc
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text(encoding="ascii")
            # comm is parenthesized and may itself contain spaces or ')' characters.
            tail = stat[stat.rfind(")") + 2:].split()
            uid = None
            for line in (entry / "status").read_text(encoding="ascii").splitlines():
                if line.startswith("Uid:"):
                    uid = int(line.split()[1])
                    break
            utime = int(tail[11])
            stime = int(tail[12])
            start_time = int(tail[19])
            snapshot[int(entry.name)] = (uid, start_time, utime + stime)
        except (OSError, ValueError, IndexError):
            # Processes can exit between readdir and reading stat/status.
            continue
    return snapshot


def sample_external_cpu(proc_reader: Callable[[Path], dict[int, tuple[int | None, int, int]]] =
                        read_proc_cpu_snapshot,
                        proc_root: Path = Path("/proc"), interval: float = 1.0,
                        current_uid: int | None = None, ticks_per_second: int | None = None,
                        sleeper: Callable[[float], None] = time.sleep) -> dict:
    """Measure other users' CPU use over a wall-clock interval, in core units."""
    if interval <= 0:
        raise ValueError("process sample interval must be positive")
    uid = os.getuid() if current_uid is None else current_uid
    ticks = int(os.sysconf("SC_CLK_TCK")) if ticks_per_second is None else ticks_per_second
    first = proc_reader(proc_root)
    sleeper(interval)
    second = proc_reader(proc_root)
    cores = []
    for pid, (owner, start, cpu_ticks) in second.items():
        previous = first.get(pid)
        if owner == uid or previous is None or previous[0] == uid or previous[1] != start:
            continue
        delta = cpu_ticks - previous[2]
        if delta < 0:
            continue
        cores.append(delta / ticks / interval)
    total = sum(cores)
    maximum = max(cores, default=0.0)
    return {"external_cpu_cores": total,
            "max_external_process_core_percent": maximum * 100.0,
            "external_process_count": len(cores),
            "sample_seconds": interval}


def external_cpu_is_idle(measurement: dict) -> tuple[bool, str]:
    total = float(measurement["external_cpu_cores"])
    maximum = float(measurement["max_external_process_core_percent"])
    if total >= IDLE_LIMITS["external_cores"]:
        return False, (f"other users consume {total:.3f} CPU cores "
                       f"(must be below {IDLE_LIMITS['external_cores']:.3f})")
    if maximum > IDLE_LIMITS["external_process_percent"]:
        return False, (f"one other-user process consumes {maximum:.2f}% of a core "
                       f"(limit {IDLE_LIMITS['external_process_percent']:g}%)")
    return True, "other-user CPU use is below limits"


def _sidecar(path: Path | None, record: dict) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
        fh.flush()


def wait_until_idle(wait_seconds: float = 60.0,
                    campaign_pids: set[int] | None = None,
                    idle_checker: Callable[[set[int]], tuple[bool, str]] = check_idle,
                    sidecar: Path | None = None, context: str = "campaign") -> None:
    if wait_seconds < 0:
        raise ValueError("wait interval must not be negative")
    pids = set(campaign_pids or ())
    pids.add(os.getpid())
    while True:
        idle, reason = idle_checker(pids)
        if idle:
            return
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        print(f"WAIT {stamp}: machine busy ({reason}); retrying in {wait_seconds:g}s",
              file=sys.stderr, flush=True)
        _sidecar(sidecar, {"type": "wait", "timestamp": stamp, "context": context,
                           "reason": reason, "wait_seconds": wait_seconds})
        time.sleep(wait_seconds)


def wait_for_run_slot(wait_seconds: float, context: str,
                      idle_checker: Callable[[set[int]], tuple[bool, str]],
                      process_sampler: Callable[[], dict], sidecar: Path | None,
                      current_pids: set[int] | None = None) -> dict:
    pids = set(current_pids or ())
    pids.add(os.getpid())
    while True:
        measurement = process_sampler()
        idle, reason = external_cpu_is_idle(measurement)
        if idle:
            return measurement
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        print(f"WAIT {stamp}: {context} blocked ({reason}); retrying in {wait_seconds:g}s",
              file=sys.stderr, flush=True)
        _sidecar(sidecar, {"type": "wait", "timestamp": stamp, "context": context,
                           "reason": reason, "wait_seconds": wait_seconds,
                           **measurement})
        time.sleep(wait_seconds)
        # Any actual idle wait must pass the campaign load-average gate afterward.
        wait_until_idle(wait_seconds, pids, idle_checker, sidecar, context)


def _seeds(spec: dict) -> list[int]:
    if "seed_range" in spec:
        lo, hi = spec["seed_range"]
        return list(range(int(lo), int(hi) + 1))
    return [int(s) for s in spec.get("seeds", [1])]


def _scaling_threads(cores: int) -> list[int]:
    values = []
    thread_count = 1
    while thread_count <= cores:
        values.append(thread_count)
        thread_count *= 2
    return sorted(set(values + [cores]))


def _threads_for(policy: str, point_config: str, engine: str, cores: int,
                 configured: list[int]) -> list[int]:
    if engine == "serial":
        return [1]
    if policy == "strong":
        return _scaling_threads(cores)
    if policy == "max":
        return [cores]
    if policy == "sensitivity":
        return sorted({t for t in (4, 8, cores) if t <= cores})
    if policy == "correctness":
        return sorted({1, cores})
    if policy == "weak":
        stem = Path(point_config).stem
        try:
            return [int(stem[1:stem.index("_")])]
        except (ValueError, IndexError):
            raise ValueError(f"weak scaling config name must be W<T>_...: {stem}")
    if policy == "fixed":
        return [int(t) for t in configured]
    raise ValueError(f"unknown thread policy {policy!r}")


def expand_points(spec: dict, cores: int, experiment: str | None = None) -> list[Point]:
    validate_spec(spec)
    experiments = spec["experiments"]
    names = [experiment] if experiment else list(experiments)
    points: list[Point] = []
    for name in names:
        if name == "E6":  # E6 consumes E5's shared C1584 runs.
            name = "E5"
        entry = experiments[name]
        config_paths = list(entry.get("configs", []))
        for pattern in entry.get("config_globs", []):
            matches = sorted(ROOT.glob(pattern))
            for path in matches:
                if name == "E4":
                    match = re.match(r"W(\d+)_", path.stem)
                    if not match or int(match.group(1)) not in _scaling_threads(cores):
                        continue
                config_paths.append(str(path.relative_to(ROOT)))
        if name == "E4":
            expected = {f"W{t}_{mode}.json" for t in _scaling_threads(cores)
                        for mode in ("direct", "memory")}
            actual = {Path(path).name for path in config_paths}
            if not expected.issubset(actual):
                missing = ", ".join(sorted(expected - actual))
                raise ValueError("E4 configs missing; run scripts/gen_configs.py on this host: " + missing)
        if not config_paths:
            raise ValueError(f"experiment {name} expands to no config files")
        for config, variant, obs in itertools.product(
                config_paths, entry["variants"], entry["obs"]):
            threads = _threads_for(entry["thread_policy"], config,
                                   variant["engine"], cores, entry.get("threads", []))
            if variant["engine"] == "parallel":
                cfg = json.loads((ROOT / config).read_text())
                managers = (1 if variant["store"] == "central" else
                            (cfg.get("engine", {}).get("shards", 0) or 4)
                            if variant["store"] == "sharded" else 0)
                budget = cores - managers
                if budget < 1:
                    raise ValueError(f"{variant['store']} requires {managers} manager cores plus a worker")
                threads = sorted({min(t, budget) for t in threads})
            for thread_count, seed, rep in itertools.product(
                    threads, _seeds(entry), range(1, int(entry["repetitions"]) + 1)):
                points.append(Point(
                    experiment=name, config=config,
                    engine=variant["engine"], store=variant["store"],
                    sched=variant["sched"], obs=obs,
                    threads=thread_count, seed=seed, rep=rep,
                    trace=bool(entry.get("trace", False)),
                ))
    return points


def config_info(path: Path) -> tuple[dict, str]:
    raw = path.read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def _base_calibration_name(cfg: dict, config_path: str) -> str:
    name = str(cfg.get("name", Path(config_path).stem))
    if name.startswith("E7_"):
        return "M_direct"
    if name.startswith("E9_M_memory_"):
        return "M_memory"
    if name.startswith("E9_micro_race_"):
        return "micro_race"
    if name.startswith("W") and "_" in name:
        return "M_" + name.split("_", 1)[1]
    if name == "M_long":
        return "M_direct"
    return name


def estimate_wall_seconds(point: Point, spec: dict, cores: int) -> float:
    calibration = spec["calibration"]
    config_path = ROOT / point.config
    cfg = json.loads(config_path.read_text()) if config_path.exists() else {}
    base_name = _base_calibration_name(cfg, point.config)
    base = float(calibration["serial_wall_s"].get(base_name, 1.0))
    if base_name == "micro_race":
        duration_scale = float(cfg.get("sim_time_s", 10.0)) / 10.0
        serial_s = base * duration_scale
    else:
        source_rate = float(cfg.get("source", {}).get(
            "rate_hz", calibration["default_source_rate_hz"]))
        sim_time = float(cfg.get("sim_time_s", calibration["default_sim_time_s"]))
        serial_s = base * source_rate / float(calibration["default_source_rate_hz"])
        serial_s *= sim_time / float(calibration["default_sim_time_s"])
    stem = Path(point.config).stem
    if stem.startswith("W"):
        try:
            serial_s *= int(stem[1:stem.index("_")]) / max(cores, 1)
        except (ValueError, IndexError):
            pass
    if point.engine == "serial":
        return serial_s
    eff = float(calibration["parallel_efficiency"])
    return serial_s / max(point.threads * eff, 1e-9)


def result_path(raw_root: Path, experiment: str, host: str | None = None) -> Path:
    host = host or socket.gethostname().split(".", 1)[0]
    return raw_root / experiment.lower() / f"{host}.jsonl"


def _trace_scenario(config: str) -> str:
    stem = Path(config).stem
    prefix = stem.split("_", 1)[0]
    return {"S": "C144", "M": "C528", "L": "C1584"}.get(prefix, stem)


def trace_product_paths(analysis_root: Path, point: Point) -> dict[str, Path]:
    if point.experiment == "E1":
        scenario = _trace_scenario(point.config)
        mode = Path(point.config).stem.rsplit("_", 1)[-1]
        stem = f"E1_{scenario}_{mode}"
        return {"csv": analysis_root / f"{stem}.csv",
                "summary": analysis_root / f"{stem}_summary.json"}
    if point.experiment == "E2":
        return {
            "heatmap": analysis_root / "E2_M_long_heatmap.csv.gz",
            "oracle_load": analysis_root / "E2_M_long_oracle_load.csv",
            "imbalance": analysis_root / "E2_imbalance.csv",
            "summary": analysis_root / "E2_M_long_summary.json",
        }
    raise ValueError(f"no trace product contract for {point.experiment}")


def trace_manifest_path(analysis_root: Path, point: Point) -> Path:
    if point.experiment == "E1":
        scenario = _trace_scenario(point.config)
        mode = Path(point.config).stem.rsplit("_", 1)[-1]
        return analysis_root / f"E1_{scenario}_{mode}_manifest.json"
    if point.experiment == "E2":
        return analysis_root / "E2_M_long_manifest.json"
    raise ValueError(f"no trace manifest contract for {point.experiment}")


def _current_git_hash() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
                              check=True, capture_output=True, text=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _raw_point_row(raw_root: Path, point: Point, config_sha: str,
                   sim_time: float | None,
                   config_hash: str | None = None) -> dict | None:
    directory = raw_root / point.experiment.lower()
    if not directory.is_dir():
        return None
    for path in sorted(directory.glob("*.jsonl")):
        for row in _existing_key_rows(path):
            extra = row.get("extra") if isinstance(row.get("extra"), dict) else {}
            if (extra.get("config_source_sha256") == config_sha
                    and extra.get("variant") == point.variant
                    and row.get("threads") == point.threads
                    and row.get("seed") == point.seed
                    and extra.get("rep") == point.rep
                    and extra.get("sim_time_override_s") == sim_time
                    and row.get("config_hash")
                    and (config_hash is None or row.get("config_hash") == config_hash)):
                return row
    return None


def _validated_trace_manifest(analysis_root: Path, point: Point,
                              config_sha: str) -> dict | None:
    products = trace_product_paths(analysis_root, point)
    manifest_path = trace_manifest_path(analysis_root, point)
    if not manifest_path.exists():
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"trace products exist but manifest is missing or invalid: {manifest_path}") from exc
    if (manifest.get("experiment") != point.experiment
            or manifest.get("config") != point.config
            or manifest.get("config_source_sha256") != config_sha):
        raise RuntimeError(
            f"refusing trace products for {point.experiment} {point.config}: "
            "config hash/source differs from current spec"
        )
    if int(manifest.get("seed", -1)) != point.seed:
        raise RuntimeError(
            f"refusing trace products for {point.experiment} {point.config}: "
            f"manifest seed {manifest.get('seed')} differs from requested seed {point.seed}"
        )
    if int(manifest.get("rep", -1)) != point.rep:
        raise RuntimeError("refusing trace products: repetition differs from requested point")
    recorded_hash = manifest.get("config_hash")
    result_line = manifest.get("result_line")
    if result_line is None:
        result_path = Path(manifest.get("trace_dir", "")) / "result_line.json"
        if result_path.is_file():
            try:
                result_line = json.loads(result_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                result_line = None
    if result_line and recorded_hash and result_line.get("config_hash") != recorded_hash:
        raise RuntimeError("refusing trace products: saved result config hash differs from manifest")
    if result_line and int(result_line.get("seed", -1)) != point.seed:
        raise RuntimeError("refusing trace products: saved result seed differs from manifest")
    if recorded_hash in (None, ""):
        raise RuntimeError("refusing trace products: manifest has no simulator config hash")
    trace_dir = Path(manifest.get("trace_dir", ""))
    trace_meta_path = trace_dir / "trace.json"
    if trace_meta_path.is_file():
        try:
            trace_meta = json.loads(trace_meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"refusing trace products: invalid retained trace metadata: {exc}") from exc
        if int(trace_meta.get("seed", -1)) != point.seed:
            raise RuntimeError("refusing trace products: retained trace metadata seed differs")
        if recorded_hash and trace_meta.get("config_hash") != recorded_hash:
            raise RuntimeError("refusing trace products: retained trace config hash differs from manifest")
        if result_line and trace_meta.get("config_hash") != result_line.get("config_hash"):
            raise RuntimeError("refusing trace products: trace config hash differs from saved result line")
    if not all(path.is_file() and path.stat().st_size > 0 for path in products.values()):
        return manifest
    if not all(name in manifest.get("products", []) for name in products):
        return manifest
    manifest["result_line"] = result_line
    return manifest


def trace_products_recorded(analysis_root: Path, point: Point, config_sha: str,
                            sim_time: float | None = None,
                            raw_root: Path | None = None) -> bool:
    products = trace_product_paths(analysis_root, point)
    try:
        manifest = _validated_trace_manifest(analysis_root, point, config_sha)
    except RuntimeError:
        raise
    if manifest is None:
        return False
    if (manifest.get("rep") != point.rep
            or manifest.get("sim_time_override_s") != sim_time
            or not all(path.is_file() and path.stat().st_size > 0
                       for path in products.values())
            or not all(name in manifest.get("products", []) for name in products)):
        return False
    row = (_raw_point_row(raw_root, point, config_sha, sim_time, manifest.get("config_hash"))
           if raw_root is not None else None)
    if row is None:
        return False
    if row.get("config_hash") != manifest.get("config_hash"):
        raise RuntimeError("refusing trace products: raw result config hash differs from manifest")
    return True


SHARED_HOST = False


def validate_host_permission(points: list[Point], current_host: str, main_host: str,
                             allow_non_main_host: bool) -> None:
    if SHARED_HOST:
        return  # explicitly requested shared-host campaign; rows record the hostname
    if allow_non_main_host and any(
            point.experiment not in {"E1", "E2"} or not point.trace for point in points):
        raise ValueError("--allow-non-main-host is only valid for traced E1/E2 points")
    if current_host != main_host and not allow_non_main_host:
        raise ValueError(
            f"campaigns run on {main_host}; use --remote-host {main_host} or run there "
            f"(this host is {current_host})"
        )
    if current_host != main_host and allow_non_main_host and not points:
        raise ValueError("--allow-non-main-host needs an explicit E1 or E2 campaign")


def _existing_filesystem_path(path: Path) -> Path:
    candidate = path.resolve()
    while not candidate.exists():
        parent = candidate.parent
        if parent == candidate:
            return Path("/")
        candidate = parent
    return candidate


def trace_disk_requirement(spec: dict, point: Point) -> tuple[int, int]:
    disk = spec.get("trace_disk_guard", {})
    estimates = disk.get("trace_estimates_gb", {})
    scratch = disk.get("analysis_scratch_gb", {})
    config_key = Path(point.config).stem
    if config_key not in estimates:
        raise ValueError(f"missing trace size estimate for {config_key} in experiments spec")
    gb = 1_000_000_000
    estimate_bytes = math.ceil(float(estimates[config_key]) * gb)
    scratch_bytes = math.ceil(float(scratch.get(config_key, 0.0)) * gb)
    minimum_bytes = math.ceil(float(disk.get("minimum_free_gb", 30.0)) * gb)
    safety_bytes = math.ceil(float(disk.get("safety_factor", 1.5)) * estimate_bytes)
    # Budget the watchdog's full trace-size allowance plus staging while preserving 30 GB.
    required_bytes = max(safety_bytes + scratch_bytes + minimum_bytes,
                         estimate_bytes + scratch_bytes + minimum_bytes,
                         minimum_bytes)
    return estimate_bytes, required_bytes


def check_trace_disk_space(path: Path, spec: dict, point: Point,
                           disk_usage: Callable[[str | os.PathLike], object] | None = None,
                           *, action: str = "traced run") -> None:
    usage_fn = disk_usage or shutil.disk_usage
    estimate_bytes, required_bytes = trace_disk_requirement(spec, point)
    filesystem_path = _existing_filesystem_path(path)
    free_bytes = int(usage_fn(filesystem_path).free)
    if free_bytes < required_bytes:
        gb = 1_000_000_000
        raise RuntimeError(
            f"refusing {action} {point.experiment} {Path(point.config).stem}: "
            f"estimated trace {estimate_bytes / gb:.1f} GB; filesystem has "
            f"{free_bytes / gb:.1f} GB free, needs at least {required_bytes / gb:.1f} GB "
            "for the safety factor, analysis staging, and 30 GB reserve"
        )


def check_analysis_disk_space(path: Path, spec: dict, point: Point,
                              disk_usage: Callable[[str | os.PathLike], object] | None = None) -> None:
    disk = spec.get("trace_disk_guard", {})
    scratch = float(disk.get("analysis_scratch_gb", {}).get(Path(point.config).stem, 0.0))
    minimum = float(disk.get("minimum_free_gb", 30.0))
    required = math.ceil((scratch + minimum) * 1_000_000_000)
    filesystem = _existing_filesystem_path(path)
    free = int((disk_usage or shutil.disk_usage)(filesystem).free)
    if free < required:
        raise RuntimeError(
            f"refusing trace analysis {point.experiment} {Path(point.config).stem}: "
            f"analysis filesystem has {free / 1e9:.1f} GB free, needs at least "
            f"{required / 1e9:.1f} GB for staging and the 30 GB reserve"
        )


def _directory_size(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for candidate in path.rglob("*"):
        try:
            if candidate.is_file():
                total += candidate.stat().st_size
        except FileNotFoundError:
            continue
    return total


def _check_trace_watchdog(trace_dir: Path, spec: dict, point: Point,
                          disk_usage: Callable[[str | os.PathLike], object] | None,
                          *, staging_paths: Iterable[Path] = ()) -> None:
    disk = spec.get("trace_disk_guard", {})
    floor = math.ceil(float(disk.get("minimum_free_gb", 30.0)) * 1_000_000_000)
    estimate, _required = trace_disk_requirement(spec, point)
    limit = math.ceil(float(disk.get("safety_factor", 1.5)) * estimate)
    usage_fn = disk_usage or shutil.disk_usage
    checked_filesystems = {_existing_filesystem_path(trace_dir)}
    for staging in staging_paths:
        checked_filesystems.add(_existing_filesystem_path(staging))
    for filesystem in checked_filesystems:
        free = int(usage_fn(filesystem).free)
        if free < floor:
            raise TraceWatchdogError(
                f"trace disk watchdog: free space fell below 30 GB during "
                f"{point.experiment} {Path(point.config).stem} "
                f"({free / 1e9:.2f} GB free on {filesystem})"
            )
    size = _directory_size(trace_dir)
    if size > limit:
        raise TraceWatchdogError(
            f"trace disk watchdog: {point.experiment} {Path(point.config).stem} trace "
            f"grew to {size / 1e9:.2f} GB, above 1.5x its {estimate / 1e9:.2f} GB estimate"
        )


def _terminate_child(proc: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGTERM)
        else:
            if proc.poll() is None:
                proc.terminate()
    except OSError:
        pass
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass
    if os.name == "posix":
        try:
            # The leader may already have exited while a helper still holds the group.
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    if proc.poll() is None:
        proc.kill()
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            pass


def _run_watched(command: list[str], trace_dir: Path, spec: dict, point: Point,
                 *, disk_usage: Callable[[str | os.PathLike], object] | None = None,
                 staging_paths: Iterable[Path] = (), poll_seconds: float = 2.0) -> subprocess.CompletedProcess:
    """Run one simulator/analyzer child while enforcing the live trace disk guard."""
    with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as stdout_file, \
            tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as stderr_file:
        proc = None
        try:
            proc = subprocess.Popen(command, stdout=stdout_file, stderr=stderr_file,
                                    text=True, start_new_session=(os.name == "posix"))
            while proc.poll() is None:
                _check_trace_watchdog(trace_dir, spec, point, disk_usage,
                                      staging_paths=staging_paths)
                time.sleep(max(0.01, poll_seconds))
            stdout_file.seek(0)
            stderr_file.seek(0)
            return subprocess.CompletedProcess(command, proc.returncode,
                                                stdout_file.read(), stderr_file.read())
        except BaseException:
            if proc is not None:
                _terminate_child(proc)
            raise


def _existing_key_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows: list[dict] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            rows.append(value)
    return rows


def point_recorded(path: Path, point: Point, git_hash: str,
                   config_sha: str, *, rows: list[dict] | None = None,
                   sim_time: float | None = None) -> bool:
    rows = _existing_key_rows(path) if rows is None else rows
    for row in rows:
        extra = row.get("extra") if isinstance(row.get("extra"), dict) else {}
        if (row.get("git_hash") == git_hash
                and extra.get("config_source_sha256") == config_sha
                and extra.get("variant") == point.variant
                and row.get("threads") == point.threads
                and row.get("seed") == point.seed
                and extra.get("rep") == point.rep
                and extra.get("sim_time_override_s") == sim_time
                and row.get("config_hash")):
            return True
    return False


def _command(binary: Path, point: Point, out: Path,
             trace_dir: Path | None = None,
             sim_time: float | None = None,
             oracle_load: Path | None = None) -> list[str]:
    cmd = [str(binary), "--config", str(ROOT / point.config),
           "--engine", point.engine, "--store", point.store,
           "--obs", point.obs, "--threads", str(point.threads),
           "--seed", str(point.seed), "--out", str(out)]
    if point.engine == "parallel":
        cmd += ["--sched", point.sched]
    if oracle_load is not None:
        cmd += ["--oracle-load", str(oracle_load)]
    if trace_dir is not None:
        cmd += ["--trace", str(trace_dir)]
    if sim_time is not None:
        cmd += ["--sim-time", str(sim_time)]
    return cmd


def _check_build_line(row: dict, allow_dirty: bool) -> None:
    if not row.get("git_hash"):
        raise RuntimeError("result line is missing git_hash")
    if "git_dirty" not in row or not isinstance(row["git_dirty"], bool):
        raise RuntimeError("result line is missing boolean git_dirty")
    if row.get("build_type") != "Release":
        if not allow_dirty:
            raise RuntimeError(
                f"refusing non-Release build ({row.get('build_type')!r}); pass --allow-dirty to override"
            )
    if row["git_dirty"] and not allow_dirty:
        raise RuntimeError("refusing dirty build; pass --allow-dirty to override")


def preflight(binary: Path, config: str, allow_dirty: bool,
              idle_wait_seconds: float,
              idle_checker: Callable[[set[int]], tuple[bool, str]] = check_idle,
              process_sampler: Callable[[], dict] = sample_external_cpu,
              sidecar: Path | None = None, seed: int = 1) -> dict:
    """Run a 1 ns serial probe to identify and validate the build before raw appends."""
    probe = Point("preflight", config, "serial", "serial", "none", "deferred", 1, seed, 1, False)
    wait_until_idle(idle_wait_seconds, {os.getpid()}, idle_checker, sidecar, "campaign-start")
    cpu_check = wait_for_run_slot(idle_wait_seconds, "preflight", idle_checker,
                                  process_sampler, sidecar, {os.getpid()})
    _sidecar(sidecar, {"type": "run", "timestamp": datetime.now(timezone.utc).isoformat(),
                       "context": "preflight", **cpu_check})
    with tempfile.TemporaryDirectory(prefix="nosig-preflight-") as temp:
        out = Path(temp) / "probe.jsonl"
        proc = subprocess.run(_command(binary, probe, out, sim_time=1e-9),
                              capture_output=True, text=True)
        if proc.returncode == 3:
            raise RuntimeError("serial engine is not implemented; cannot identify the build")
        if proc.returncode != 0:
            raise RuntimeError(f"build preflight failed ({proc.returncode}): {proc.stderr.strip()}")
        lines = out.read_text(encoding="utf-8").splitlines() if out.exists() else []
        if not lines:
            raise RuntimeError("build preflight returned success without a result line")
        row = json.loads(lines[-1])
        _check_build_line(row, allow_dirty)
        return row


def _metadata(cfg: dict, point: Point, source_sha: str, cores: int,
              trace_dir: Path | None, host_cpu_model: str,
              main_host: str, non_main_host_allowed: bool) -> dict:
    satellites = cfg.get("constellation", {})
    ground = cfg.get("ground", {})
    regions = ground.get("regions")
    if regions is None:
        station_count = int(ground.get("stations_per_region", 15)) * 4
    else:
        station_count = sum(int(r.get("count", 0)) for r in regions)
    extra = {
        "experiment": point.experiment,
        "variant": point.variant,
        "rep": point.rep,
        "physical_cores": cores,
        "cpu_model": host_cpu_model,
        "config_source_sha256": source_sha,
        "main_host": main_host,
        "allow_non_main_host": non_main_host_allowed,
        "num_satellites": int(satellites.get("planes", 12))
                           * int(satellites.get("sats_per_plane", 12)),
        "num_stations": station_count,
        "source_rate_hz": float(cfg.get("source", {}).get("rate_hz", 1e9)),
        "sim_time_s_config": float(cfg.get("sim_time_s", 10.0)),
        "cutoff_ms": cfg.get("station", {}).get("cutoff_ms"),
    }
    if trace_dir is not None:
        try:
            extra["trace_dir"] = str(trace_dir.resolve().relative_to(ROOT))
        except ValueError:
            extra["trace_dir"] = str(trace_dir.resolve())
    return extra


def append_raw(path: Path, row: dict, point: Point, git_hash: str,
               config_sha: str, allow_dirty: bool) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        fh.seek(0)
        def is_duplicate(line: str) -> bool:
            try:
                previous = json.loads(line)
            except json.JSONDecodeError:
                return False
            extra = previous.get("extra") if isinstance(previous.get("extra"), dict) else {}
            identity = (extra.get("config_source_sha256") == config_sha
                    and extra.get("variant") == point.variant
                    and previous.get("threads") == point.threads
                    and previous.get("seed") == point.seed
                    and extra.get("rep") == point.rep
                    and extra.get("sim_time_override_s") == row.get("extra", {}).get("sim_time_override_s")
                    and previous.get("config_hash") == row.get("config_hash"))
            return identity and (point.trace or previous.get("git_hash") == git_hash)

        for line in fh:
            if is_duplicate(line):
                return False
        if point.trace:
            for other_path in sorted(path.parent.glob("*.jsonl")):
                if other_path == path:
                    continue
                try:
                    with other_path.open(encoding="utf-8") as other:
                        if any(is_duplicate(line) for line in other):
                            return False
                except OSError:
                    continue
        _check_build_line(row, allow_dirty)
        fh.seek(0, os.SEEK_END)
        fh.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
        return True


def _recover_trace_raw(analysis_root: Path, raw_root: Path, point: Point,
                       config_sha: str, sim_time: float | None) -> bool:
    manifest = _validated_trace_manifest(analysis_root, point, config_sha)
    if manifest is None:
        return False
    products = trace_product_paths(analysis_root, point)
    if (not all(path.is_file() and path.stat().st_size > 0 for path in products.values())
            or not all(name in manifest.get("products", []) for name in products)
            or manifest.get("sim_time_override_s") != sim_time):
        return False
    saved_hash = str(manifest.get("git_hash") or
                     (manifest.get("result_line") or {}).get("git_hash") or "unknown")
    current_hash = _current_git_hash()
    if saved_hash != current_hash:
        print(
            f"warning: reusing {point.experiment} {Path(point.config).stem} products from "
            f"git {saved_hash}; current checkout is {current_hash}",
            file=sys.stderr,
        )
    existing = _raw_point_row(raw_root, point, config_sha, sim_time,
                              manifest.get("config_hash"))
    if existing is not None:
        if existing.get("config_hash") != manifest.get("config_hash"):
            raise RuntimeError("refusing trace products: raw result config hash differs from manifest")
        manifest["raw_appended"] = True
        manifest["result_line"] = manifest.get("result_line") or existing
        _write_json_atomic(trace_manifest_path(analysis_root, point), manifest)
        return True
    row = manifest.get("result_line")
    if not isinstance(row, dict):
        return False
    saved_hash = str(manifest.get("git_hash") or row.get("git_hash") or "unknown")
    output = result_path(raw_root, point.experiment)
    append_raw(output, row, point, saved_hash, config_sha, allow_dirty=True)
    manifest["result_line"] = row
    manifest["raw_appended"] = True
    _write_json_atomic(trace_manifest_path(analysis_root, point), manifest)
    return _raw_point_row(raw_root, point, config_sha, sim_time,
                           manifest.get("config_hash")) is not None


def _trace_dir(analysis_root: Path, point: Point) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    safe_variant = point.variant.replace("/", "-")
    return (analysis_root / "traces" / point.experiment.lower()
            / Path(point.config).stem / safe_variant
            / f"t{point.threads}-s{point.seed}-r{point.rep}-{stamp}")


def _write_json_atomic(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        temp_path.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n",
                             encoding="utf-8")
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def _copy_atomic(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_path = target.with_name(target.name + f".{os.getpid()}.tmp")
    try:
        shutil.copyfile(source, temp_path)
        os.replace(temp_path, target)
    finally:
        temp_path.unlink(missing_ok=True)


def _compact_e2_heatmap(source: Path, target: Path, *, scenario: str | None = None,
                        rep: int | None = None, thread_count: int | None = None,
                        watchdog: Callable[[], None] | None = None) -> None:
    """Reduce the 1.93 GB plotting contract to sparse 100 ms per-LP rows."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_path = target.with_name(target.name + f".{os.getpid()}.tmp")
    fields = ("scenario", "rep", "thread_count", "bin", "start_ms",
              "lp", "region", "events")
    current_bin: int | None = None
    aggregated: dict[int, tuple[str, int]] = {}
    output_rows = 0
    try:
        with source.open(encoding="utf-8", newline="") as input_fh, \
                gzip.open(temp_path, "wt", encoding="utf-8", newline="", compresslevel=6) as output_fh:
            rows = csv.DictReader(input_fh)
            required = {"scenario", "rep", "thread_count", "bin", "lp", "region", "events"}
            if not required.issubset(rows.fieldnames or []):
                raise RuntimeError("E2 intermediate is missing required plotting columns")
            # The analyzer's intermediate is derived from trace/config metadata. Read a small
            # prefix to discover its cohort and largest placement, then validate it while
            # streaming the full file.
            prefix = []
            observed_scenarios: set[str] = set()
            observed_reps: set[int] = set()
            observed_threads: set[int] = set()
            while len(prefix) < 1000:
                row = next(rows, None)
                if row is None:
                    break
                prefix.append(row)
                observed_scenarios.add(str(row["scenario"]))
                observed_reps.add(int(row["rep"]))
                observed_threads.add(int(row["thread_count"]))
            if not prefix:
                raise RuntimeError("E2 intermediate has no data rows; refusing empty heatmap")
            actual_scenario = scenario or next(iter(observed_scenarios))
            actual_rep = rep if rep is not None else next(iter(observed_reps))
            actual_threads = thread_count if thread_count is not None else max(observed_threads)
            if observed_scenarios != {actual_scenario} or observed_reps != {actual_rep}:
                raise RuntimeError("E2 intermediate scenario/repetition does not match trace metadata")
            if actual_threads not in observed_threads:
                raise RuntimeError("E2 intermediate does not contain its selected thread count")
            writer = csv.DictWriter(output_fh, fieldnames=fields, lineterminator="\n")
            writer.writeheader()

            def flush() -> None:
                nonlocal output_rows
                if current_bin is None:
                    return
                for lp in sorted(aggregated):
                    region, events = aggregated[lp]
                    writer.writerow({
                        "scenario": actual_scenario, "rep": actual_rep,
                        "thread_count": actual_threads,
                        "bin": current_bin, "start_ms": current_bin * 100,
                        "lp": lp, "region": region, "events": events,
                    })
                    output_rows += 1

            all_rows = itertools.chain(prefix, rows)
            last_watchdog = time.monotonic()
            seen_threads = set(observed_threads)
            for row_index, row in enumerate(all_rows, 1):
                row_threads = int(row["thread_count"])
                seen_threads.add(row_threads)
                if (watchdog is not None
                        and (row_index % 1000 == 0
                             or time.monotonic() - last_watchdog >= 2.0)):
                    watchdog()
                    last_watchdog = time.monotonic()
                if (str(row["scenario"]) != actual_scenario
                        or int(row["rep"]) != actual_rep):
                    raise RuntimeError("E2 intermediate contains mixed scenario/repetition rows")
                if int(row["thread_count"]) != actual_threads:
                    continue
                coarse_bin = int(row["bin"]) // 10
                if current_bin is not None and coarse_bin != current_bin:
                    flush()
                    aggregated.clear()
                current_bin = coarse_bin
                lp = int(row["lp"])
                region = row["region"]
                events = int(row["events"])
                previous = aggregated.get(lp)
                if previous is not None:
                    if previous[0] != region:
                        raise RuntimeError(f"E2 LP {lp} changed region within trace")
                    events += previous[1]
                aggregated[lp] = (region, events)
            flush()
            if max(seen_threads) != actual_threads:
                raise RuntimeError(
                    f"E2 selected thread count {actual_threads} was not the maximum "
                    f"in the full intermediate ({max(seen_threads)})"
                )
        if temp_path.stat().st_size <= 0 or output_rows == 0:
            raise RuntimeError("E2 compact heatmap has no selected rows")
        os.replace(temp_path, target)
    finally:
        temp_path.unlink(missing_ok=True)


def _remove_partial_products(analysis_root: Path, point: Point) -> None:
    for path in (*trace_product_paths(analysis_root, point).values(),
                 trace_manifest_path(analysis_root, point)):
        path.unlink(missing_ok=True)


# Raw event streams of a trace. The analysis products are derived from them, so they are
# always removed after a successful analysis, whatever their size.
_TRACE_STREAMS = ("ops.csv.gz", "obs.csv.gz", "naive.csv.gz")
_TRACE_KEEP = ("trace.json", "lps.csv")
_TRACE_RESIDUAL_LIMIT = 200_000_000


def _prune_trace_files(trace_dir: Path) -> None:
    files = [path for path in trace_dir.rglob("*") if path.is_file()]
    for path in files:
        if path.name in _TRACE_STREAMS or (path.name not in _TRACE_KEEP
                                           and path.stat().st_size > _TRACE_RESIDUAL_LIMIT):
            path.unlink()
    # Whatever is left (per-window and per-LP bins) is only a convenience copy: drop the
    # largest files until the directory is small, instead of failing a finished run.
    rest = sorted((path for path in files if path.exists() and path.name not in _TRACE_KEEP),
                  key=lambda path: path.stat().st_size, reverse=True)
    for path in rest:
        if _directory_size(trace_dir) <= _TRACE_RESIDUAL_LIMIT:
            break
        path.unlink()
    remaining = _directory_size(trace_dir)
    if remaining > _TRACE_RESIDUAL_LIMIT:
        raise RuntimeError(
            f"trace pruning left {remaining / 1_000_000:.1f} MB in {trace_dir}; "
            "expected at most 200 MB"
        )


def _hash_files(paths: Iterable[Path]) -> dict[str, str] | None:
    values = {}
    for path in paths:
        if not path.is_file():
            return None
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
                digest.update(chunk)
        values[path.name] = digest.hexdigest()
    return values


def _prune_verified_duplicate_traces(parent: Path, chosen: Path, point: Point,
                                     trace_meta: dict, stream_hashes: dict[str, str] | None) -> int:
    if not stream_hashes:
        return 0
    comparable_meta = ("seed", "config_hash", "sim_time_ns", "ops_end_ns", "lookahead_ns")
    removed = 0
    for candidate in sorted(parent.glob(f"t{point.threads}-s{point.seed}-r*-*")):
        if candidate == chosen or not (candidate / "trace.json").is_file():
            continue
        try:
            candidate_meta = json.loads((candidate / "trace.json").read_text(encoding="utf-8"))
            if any(candidate_meta.get(key) != trace_meta.get(key) for key in comparable_meta):
                continue
            candidate_streams = _hash_files(candidate / name for name in stream_hashes)
            if candidate_streams != stream_hashes:
                continue
            _prune_trace_files(candidate)
            removed += 1
            print(f"PRUNED duplicate trace streams in {candidate}")
        except (OSError, json.JSONDecodeError):
            continue
    return removed


def _expected_event_count(row: dict | None) -> int | None:
    if not row:
        return None
    metrics = row.get("metrics") if isinstance(row.get("metrics"), dict) else {}
    counts = metrics.get("counts") if isinstance(metrics.get("counts"), dict) else {}
    for key in ("events", "event_count", "total_events"):
        value = counts.get(key, row.get(key))
        if isinstance(value, int):
            return value
    return None


def _trace_integrity(point: Point, trace_meta: dict, product: Path,
                     result_row: dict | None) -> dict:
    warnings: list[str] = []
    expected_events = _expected_event_count(result_row)
    observed_events = 0
    expected_rows = observed_rows = None
    if point.experiment == "E1":
        lookahead = int(trace_meta["lookahead_ns"])
        end = int(trace_meta["ops_end_ns"])
        expected_rows = (end + lookahead - 1) // lookahead
        indexes: list[int] = []
        with product.open(encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                indexes.append(int(row["window"]))
                observed_events += int(row["window_events"])
        observed_rows = len(indexes)
        if indexes != list(range(expected_rows)):
            warnings.append(f"E1 windows cover {observed_rows}/{expected_rows} expected windows")
        if (expected_events is not None
                and int(trace_meta["ops_end_ns"]) >= int(trace_meta["sim_time_ns"])
                and observed_events != expected_events):
            warnings.append(
                f"E1 trace has {observed_events} window events; result row has {expected_events}"
            )
    else:
        expected_rows = (int(trace_meta["sim_time_ns"]) + 99_999_999) // 100_000_000
        group_totals: dict[tuple[int, str], dict[int, int]] = {}
        with product.open(encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                threads = int(row["thread_count"])
                placement = str(row["placement"])
                bin_id = int(row["bin"])
                group_totals.setdefault((threads, placement), {})[bin_id] = int(row["events"])
        largest_threads = max((threads for threads, _placement in group_totals), default=0)
        totals = group_totals.get((largest_threads, "static-geo"), {})
        observed_rows = len(totals)
        if expected_rows and observed_rows != expected_rows:
            warnings.append(f"E2 bins cover {observed_rows}/{expected_rows} expected 100 ms bins")
        observed_events = sum(totals.values())
        if expected_events is not None and group_totals and observed_events != expected_events:
            warnings.append(
                f"E2 trace has {observed_events} binned events; result row has {expected_events}"
            )
    return {"trace_complete": not warnings, "trace_warnings": warnings,
            "expected_event_count": expected_events, "observed_event_count": observed_events,
            "expected_bins_or_windows": expected_rows, "observed_bins_or_windows": observed_rows}


@_interruptible
def process_trace_products(trace_dir: Path, point: Point, analysis_root: Path,
                           config_sha: str, tools_dir: Path = ROOT / "build",
                           *, main_host: str, host: str,
                           non_main_host_allowed: bool = False,
                           sim_time: float | None = None,
                           spec: dict | None = None,
                           result_row: dict | None = None,
                           git_hash: str | None = None,
                           disk_usage: Callable[[str | os.PathLike], object] | None = None,
                           poll_seconds: float = 2.0,
                           owned_trace: bool = False,
                           raw_appended: bool = False) -> dict[str, Path]:
    """Create validated compact plot inputs, then remove bulky raw trace streams."""
    products = trace_product_paths(analysis_root, point)
    manifest_path = trace_manifest_path(analysis_root, point)
    analysis_root.mkdir(parents=True, exist_ok=True)
    _remove_partial_products(analysis_root, point)
    trace_meta_path = trace_dir / "trace.json"
    try:
        if spec is None:
            spec = read_spec()
        _check_trace_watchdog(trace_dir, spec, point, disk_usage)
        if not trace_meta_path.is_file() or trace_meta_path.stat().st_size <= 0:
            raise RuntimeError(f"trace is missing non-empty metadata: {trace_meta_path}")
        trace_meta = json.loads(trace_meta_path.read_text(encoding="utf-8"))
        if int(trace_meta.get("seed", -1)) != point.seed:
            raise RuntimeError(f"trace seed does not match requested seed {point.seed}")
        if result_row is not None:
            if int(result_row.get("seed", -1)) != point.seed:
                raise RuntimeError(f"saved result seed does not match requested seed {point.seed}")
            if result_row.get("config_hash") != trace_meta.get("config_hash"):
                raise RuntimeError("trace config hash differs from simulator result line")
            _write_json_atomic(trace_dir / "result_line.json", result_row)
        if point.experiment == "E1":
            binary = tools_dir / "strict_bound"
            if not binary.is_file():
                raise RuntimeError(f"missing E1 analysis tool: {binary}")
            scenario = _trace_scenario(point.config)
            mode = Path(point.config).stem.rsplit("_", 1)[-1]
            with tempfile.TemporaryDirectory(prefix="nosig-e1-analysis-",
                                             dir=analysis_root) as temp:
                temp_root = Path(temp)
                output = temp_root / products["csv"].name
                proc = _run_watched(
                    [str(binary), str(trace_dir), str(output), scenario, mode, str(point.rep)],
                    trace_dir, spec, point, disk_usage=disk_usage,
                    staging_paths=(temp_root,), poll_seconds=poll_seconds,
                )
                if proc.returncode:
                    raise RuntimeError(
                        f"E1 analysis failed ({proc.returncode}): {proc.stderr.strip()}"
                    )
                if not output.is_file() or output.stat().st_size <= 0:
                    raise RuntimeError("E1 analysis returned without a non-empty CSV")
                try:
                    summary = json.loads(proc.stdout)
                except json.JSONDecodeError as exc:
                    raise RuntimeError(f"E1 analysis returned invalid JSON: {exc}") from exc
                integrity = _trace_integrity(point, trace_meta, output, result_row)
                summary.update(integrity)
                if integrity["trace_warnings"]:
                    print("warning: " + "; ".join(integrity["trace_warnings"]), file=sys.stderr)
                _copy_atomic(output, products["csv"])
                _write_json_atomic(products["summary"], summary)
        elif point.experiment == "E2":
            binary = tools_dir / "imbalance"
            if not binary.is_file():
                raise RuntimeError(f"missing E2 analysis tool: {binary}")
            with tempfile.TemporaryDirectory(prefix="nosig-e2-analysis-",
                                             dir=analysis_root) as temp:
                temp_root = Path(temp)
                proc = _run_watched(
                    [str(binary), str(trace_dir), str(temp_root), str(point.rep)],
                    trace_dir, spec, point, disk_usage=disk_usage,
                    staging_paths=(temp_root,), poll_seconds=poll_seconds,
                )
                if proc.returncode:
                    raise RuntimeError(
                        f"E2 analysis failed ({proc.returncode}): {proc.stderr.strip()}"
                    )
                try:
                    summary = json.loads(proc.stdout)
                except json.JSONDecodeError as exc:
                    raise RuntimeError(f"E2 analysis returned invalid JSON: {exc}") from exc
                generated = {
                    "oracle_load": temp_root / "E2_M_long_oracle_load.csv",
                    "imbalance": temp_root / "E2_imbalance.csv",
                    "intermediate": temp_root / "E2_M_long.csv",
                }
                for key in ("oracle_load", "imbalance", "intermediate"):
                    path = generated[key]
                    if not path.is_file() or path.stat().st_size <= 0:
                        raise RuntimeError(f"E2 analysis did not produce non-empty {path.name}")
                _copy_atomic(generated["oracle_load"], products["oracle_load"])
                _copy_atomic(generated["imbalance"], products["imbalance"])
                _compact_e2_heatmap(
                    generated["intermediate"], products["heatmap"],
                    scenario=_trace_scenario(point.config), rep=point.rep,
                    watchdog=lambda: _check_trace_watchdog(
                        trace_dir, spec, point, disk_usage, staging_paths=(temp_root,),
                    ),
                )
                integrity = _trace_integrity(point, trace_meta, generated["imbalance"], result_row)
                if integrity["trace_warnings"]:
                    print("warning: " + "; ".join(integrity["trace_warnings"]), file=sys.stderr)
                _write_json_atomic(products["summary"],
                                   {"medians": summary, **integrity})
        else:
            raise RuntimeError(f"tracing is not supported for {point.experiment}")

        for name, path in products.items():
            if not path.is_file() or path.stat().st_size <= 0:
                raise RuntimeError(f"analysis product {name} is missing or empty: {path}")
        if point.experiment == "E2":
            legacy_intermediate = analysis_root / "E2_M_long.csv"
            if legacy_intermediate.is_file() and legacy_intermediate.stat().st_size > 200_000_000:
                legacy_intermediate.unlink()
        manifest = {
            "experiment": point.experiment,
            "config": point.config,
            "config_source_sha256": config_sha,
            "seed": point.seed,
            "rep": point.rep,
            "git_hash": (result_row or {}).get("git_hash") or git_hash or _current_git_hash(),
            "config_hash": trace_meta.get("config_hash"),
            "sim_time_override_s": sim_time,
            "trace_config_hash": trace_meta.get("config_hash"),
            "trace_sim_time_ns": trace_meta.get("sim_time_ns"),
            "trace_dir": str(trace_dir.resolve()),
            "processed_host": host,
            "main_host": main_host,
            "allow_non_main_host": non_main_host_allowed,
            "products": sorted(products),
            "result_line": result_row,
            "raw_appended": bool(raw_appended),
            "trace_complete": integrity["trace_complete"],
            "trace_warnings": integrity["trace_warnings"],
        }
        _write_json_atomic(manifest_path, manifest)
        _prune_trace_files(trace_dir)
        return products
    except BaseException:
        _remove_partial_products(analysis_root, point)
        if owned_trace:
            shutil.rmtree(trace_dir, ignore_errors=True)
        raise


@_interruptible
def process_existing_traces(spec: dict, experiment: str, analysis_root: Path,
                            tools_dir: Path, *, main_host: str,
                            host: str | None = None,
                            raw_root: Path = ROOT / "results" / "raw",
                            sim_time: float | None = None,
                            disk_usage: Callable[[str | os.PathLike], object] | None = None,
                            poll_seconds: float = 2.0) -> tuple[int, int]:
    if experiment not in {"E1", "E2"}:
        raise ValueError("existing trace processing supports E1 or E2")
    host = host or socket.gethostname().split(".", 1)[0]
    points = expand_points(spec, 1, experiment)
    processed = skipped = 0
    for point in points:
        _, config_sha = config_info(ROOT / point.config)
        if _recover_trace_raw(analysis_root, raw_root, point, config_sha, sim_time):
            print(f"RECOVERED raw row for {point.experiment} {point.config} seed={point.seed}")
            skipped += 1
            continue
        if trace_products_recorded(analysis_root, point, config_sha, sim_time, raw_root):
            print(f"SKIP processed {point.experiment} {point.config} seed={point.seed} rep={point.rep}")
            skipped += 1
            continue
        variant_path = point.variant.replace("/", "-")
        parent = (analysis_root / "traces" / point.experiment.lower()
                  / Path(point.config).stem / variant_path)
        candidates = sorted(parent.glob(f"t{point.threads}-s{point.seed}-r{point.rep}-*"))
        candidates = [path for path in candidates if (path / "trace.json").is_file()]
        if not candidates:
            print(f"MISSING trace {point.experiment} {point.config} seed={point.seed} rep={point.rep}",
                  file=sys.stderr)
            continue
        trace_dir = max(candidates, key=lambda path: path.stat().st_mtime_ns)
        check_trace_disk_space(trace_dir, spec, point, disk_usage,
                               action="existing trace analysis")
        check_analysis_disk_space(analysis_root, spec, point, disk_usage)
        trace_meta = json.loads((trace_dir / "trace.json").read_text(encoding="utf-8"))
        result_row = _raw_point_row(raw_root, point, config_sha, sim_time,
                                    trace_meta.get("config_hash"))
        streams = ("ops.csv.gz", "window_bins.csv.gz") if point.experiment == "E1" else (
            "lp_bins.csv.gz", "lps.csv")
        stream_hashes = _hash_files(trace_dir / name for name in streams)
        try:
            process_trace_products(trace_dir, point, analysis_root, config_sha, tools_dir,
                                   main_host=main_host, host=host, spec=spec,
                                   result_row=result_row, sim_time=sim_time,
                                   disk_usage=disk_usage, poll_seconds=poll_seconds)
        except Exception:
            raise
        _prune_verified_duplicate_traces(parent, trace_dir, point, trace_meta, stream_hashes)
        print(f"PROCESSED {point.experiment} {point.config} -> {trace_manifest_path(analysis_root, point)}")
        processed += 1
    return processed, skipped


def _oracle_load_path(analysis_root: Path, config: str, source_sha: str, seed: int = 1) -> Path:
    return analysis_root / "oracle_load" / f"{Path(config).stem}-{source_sha[:16]}-s{seed}.csv"


def ensure_oracle_load(binary: Path, config: str, source_sha: str,
                       analysis_root: Path, idle_wait_seconds: float,
                       idle_checker: Callable[[set[int]], tuple[bool, str]],
                       allow_dirty: bool,
                       process_sampler: Callable[[], dict] = sample_external_cpu,
                       sidecar: Path | None = None, seed: int = 1,
                       sim_time: float | None = None) -> Path:
    """Export complete serial event/memory/pairing totals without writing an operation trace."""
    from placement_pilot import write_pilot
    load_path = _oracle_load_path(analysis_root, config, source_sha, seed)
    if sim_time is not None:
        load_path = load_path.with_name(load_path.stem + f"-t{sim_time!r}.csv")
    if load_path.exists() and Path(str(load_path)+".sa.json").exists():
        return load_path
    pilot = Point("pilot", config, "serial", "serial", "none", "deferred", 1, seed, 1, False)
    cpu_check = wait_for_run_slot(idle_wait_seconds, "placement pilot", idle_checker,
                                  process_sampler, sidecar, {os.getpid()})
    _sidecar(sidecar, {"type": "run", "timestamp": datetime.now(timezone.utc).isoformat(),
                       "context": "placement pilot", **cpu_check})
    with tempfile.TemporaryDirectory(prefix="nosig-placement-pilot-") as temp:
        out = Path(temp) / "pilot.jsonl"
        proc = subprocess.run(_command(binary, pilot, out, sim_time=sim_time)+["--pilot"],
                              capture_output=True, text=True)
        if proc.returncode:
            raise RuntimeError(f"placement pilot failed ({proc.returncode}): {proc.stderr.strip()}")
        row = json.loads(out.read_text().splitlines()[-1])
        _check_build_line(row, allow_dirty)
        write_pilot(row,load_path)
    return load_path


@_interruptible
def run_campaign(points: list[Point], spec: dict, binary: Path, raw_root: Path,
                 analysis_root: Path, allow_dirty: bool = False,
                 idle_wait_seconds: float = 60.0,
                 idle_checker: Callable[[set[int]], tuple[bool, str]] = check_idle,
                 process_sampler: Callable[[], dict] = sample_external_cpu,
                 sim_time: float | None = None,
                 non_main_host_allowed: bool = False,
                 main_host: str | None = None,
                 disk_usage: Callable[[str | os.PathLike], object] | None = None,
                 poll_seconds: float = 2.0) -> tuple[int, int]:
    if not points:
        return 0, 0
    main_host = main_host or spec.get("main_host") or socket.gethostname().split(".", 1)[0]
    sidecar = analysis_root / "idle_checks.jsonl"

    pending: list[tuple[Point, dict, str, Path, list[dict]]] = []
    done = skipped = 0
    # Parse each result file once: rows can be large (E9: ~170 kB each), and one parsed copy
    # per point exhausted the memory of the host (85 GB for 800 points).
    rows_by_output: dict[Path, list[dict]] = {}
    for index, point in enumerate(points, 1):
        config_path = ROOT / point.config
        cfg, source_sha = config_info(config_path)
        output = result_path(raw_root, point.experiment)
        if output not in rows_by_output:
            rows_by_output[output] = _existing_key_rows(output)
        rows = rows_by_output[output]
        if point.trace:
            if trace_products_recorded(analysis_root, point, source_sha, sim_time, raw_root):
                _recover_trace_raw(analysis_root, raw_root, point, source_sha, sim_time)
                print(f"SKIP [{index}/{len(points)}] {point.experiment} {point.config} "
                      f"{point.variant} T={point.threads} seed={point.seed} rep={point.rep} "
                      "(products, manifest, and raw row exist)")
                skipped += 1
                continue
            if _recover_trace_raw(analysis_root, raw_root, point, source_sha, sim_time):
                print(f"RECOVERED [{index}/{len(points)}] raw row from saved trace result")
                skipped += 1
                continue
        if point.trace:
            check_trace_disk_space(_trace_dir(analysis_root, point), spec, point, disk_usage)
            check_analysis_disk_space(analysis_root, spec, point, disk_usage)
        pending.append((point, cfg, source_sha, output, rows))
    if not pending:
        return done, skipped

    probe = preflight(binary, points[0].config, allow_dirty, idle_wait_seconds,
                      idle_checker, process_sampler, sidecar, seed=points[0].seed)
    expected_git_hash = probe["git_hash"]
    cores = physical_cores()
    host_cpu_model = cpu_model()
    point_indexes = {id(point): i for i, point in enumerate(points, 1)}

    for point, cfg, source_sha, output, rows in pending:
        index = point_indexes[id(point)]
        if (not point.trace and point_recorded(output, point, expected_git_hash, source_sha,
                                               rows=rows, sim_time=sim_time)):
            print(f"SKIP [{index}/{len(points)}] {point.experiment} {point.config} "
                  f"{point.variant} T={point.threads} seed={point.seed} rep={point.rep}")
            skipped += 1
            continue

        context = (f"{point.experiment} {point.config} {point.variant} T={point.threads} "
                   f"seed={point.seed} rep={point.rep}")
        cpu_check = wait_for_run_slot(idle_wait_seconds, context, idle_checker,
                                      process_sampler, sidecar, {os.getpid()})
        _sidecar(sidecar, {"type": "run", "timestamp": datetime.now(timezone.utc).isoformat(),
                           "experiment": point.experiment, "config": point.config,
                           "variant": point.variant, "threads": point.threads,
                           "seed": point.seed, "rep": point.rep, **cpu_check})
        trace_path = _trace_dir(analysis_root, point) if point.trace else None
        trace_products_ready = False
        try:
            if trace_path is not None:
                check_trace_disk_space(trace_path, spec, point, disk_usage)
                check_analysis_disk_space(analysis_root, spec, point, disk_usage)
                trace_path.parent.mkdir(parents=True, exist_ok=True)
                trace_path.mkdir(parents=True, exist_ok=False)
            with tempfile.TemporaryDirectory(prefix="nosig-run-") as temp:
                tmp_out = Path(temp) / "result.jsonl"
                oracle_load = None
                if point.engine == "parallel" and point.sched in ("static-oracle", "static-sa"):
                    oracle_load = ensure_oracle_load(
                        binary, point.config, source_sha, analysis_root,
                        idle_wait_seconds, idle_checker, allow_dirty,
                        process_sampler, sidecar, seed=point.seed, sim_time=sim_time,
                    )
                cmd = _command(binary, point, tmp_out, trace_path,
                               oracle_load=oracle_load, sim_time=sim_time)
                print(f"RUN  [{index}/{len(points)}] {shlex.join(cmd)}", flush=True)
                proc = (_run_watched(cmd, trace_path, spec, point,
                                     disk_usage=disk_usage, poll_seconds=poll_seconds)
                        if trace_path is not None
                        else subprocess.run(cmd, capture_output=True, text=True))
                if proc.returncode == 3:
                    if trace_path is not None:
                        shutil.rmtree(trace_path, ignore_errors=True)
                    skipped += 1
                    print(f"SKIP [{index}/{len(points)}] {point.variant} is not implemented")
                    continue
                if proc.returncode != 0:
                    detail = proc.stderr.strip() or proc.stdout.strip() or "no diagnostic output"
                    raise RuntimeError(
                        f"{point.experiment} run failed with exit {proc.returncode}: {detail}"
                    )
                lines = tmp_out.read_text(encoding="utf-8").splitlines() if tmp_out.exists() else []
                if len(lines) != 1:
                    raise RuntimeError(f"expected one result line from nosig, got {len(lines)}")
                row = json.loads(lines[0])
                _check_build_line(row, allow_dirty)
                if row.get("git_hash") != expected_git_hash:
                    raise RuntimeError("git_hash changed during campaign; refusing to mix builds")
                extra = row.get("extra") if isinstance(row.get("extra"), dict) else {}
                extra.update(_metadata(cfg, point, source_sha, cores, trace_path,
                                       host_cpu_model, main_host, non_main_host_allowed))
                if sim_time is not None:
                    extra["sim_time_override_s"] = sim_time
                row["extra"] = extra
                if trace_path is not None:
                    process_trace_products(
                        trace_path, point, analysis_root, source_sha,
                        main_host=main_host,
                        host=socket.gethostname().split(".", 1)[0],
                        non_main_host_allowed=non_main_host_allowed,
                        sim_time=sim_time,
                        spec=spec, result_row=row, git_hash=expected_git_hash,
                        disk_usage=disk_usage, poll_seconds=poll_seconds,
                        owned_trace=True,
                    )
                    trace_products_ready = True
                appended = append_raw(output, row, point, expected_git_hash,
                                      source_sha, allow_dirty)
                if point.trace:
                    manifest_path = trace_manifest_path(analysis_root, point)
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                    manifest["raw_appended"] = True
                    manifest["result_line"] = row
                    _write_json_atomic(manifest_path, manifest)
                if appended:
                    done += 1
                    try:
                        display_path = output.resolve().relative_to(ROOT)
                    except ValueError:
                        display_path = output.resolve()
                    print(f"DONE [{index}/{len(points)}] -> {display_path}")
                else:
                    skipped += 1
                    print(f"SKIP [{index}/{len(points)}] duplicate already appended")
        except BaseException as exc:
            if trace_path is not None and not trace_products_ready:
                shutil.rmtree(trace_path, ignore_errors=True)
                if isinstance(exc, (CampaignInterrupted, TraceWatchdogError)):
                    raise
                raise RuntimeError(
                    f"{point.experiment} traced point failed; partial trace removed: {exc}"
                ) from exc
            raise
    return done, skipped


def dry_run(spec: dict, cores: int, raw_root: Path,
            experiment: str | None = None, host: str | None = None,
            analysis_root: Path = ROOT / "results" / "analysis") -> str:
    all_points = expand_points(spec, cores, experiment)
    names = [experiment] if experiment else list(spec["experiments"])
    if experiment is None and "E5" in names:
        names.insert(names.index("E5")+1, "E6")
    lines = [
        f"Experiment plan on {host or spec.get('main_host') or socket.gethostname().split('.', 1)[0]} "
        f"({cores} physical cores)",
        f"Calibration: {'PROVISIONAL' if spec['calibration'].get('placeholder', True) else 'measured'}; "
        f"parallel efficiency {spec['calibration']['parallel_efficiency']:.0%}; "
        "no setup, pilot, trace overhead or idle waits included.",
    ]
    total_runs = 0
    total_seconds = 0.0
    try:
        current_git_hash = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT,
            check=True, capture_output=True, text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        current_git_hash = ""
    dry_rows_by_path: dict[Path, list[dict]] = {}
    for name in names:
        if name == "E6":
            lines.append("E6: 0 additional runs, 0.0000 machine-hours (shared with E5)")
            continue
        source_name = "E5" if name == "E6" else name
        points = [p for p in all_points if p.experiment == source_name]
        remaining = []
        for point in points:
            path = result_path(raw_root, point.experiment, host)
            cfg, source_sha = config_info(ROOT / point.config)
            if point.trace and trace_products_recorded(
                    analysis_root, point, source_sha, raw_root=raw_root):
                continue
            if point.trace:
                remaining.append(point)
                continue
            # Count a point as resumable only when the build hash is known in its file.
            if path not in dry_rows_by_path:
                dry_rows_by_path[path] = _existing_key_rows(path)
            rows = dry_rows_by_path[path]
            recorded = any(
                row.get("git_hash") == current_git_hash and current_git_hash
                and (row.get("extra") or {}).get("config_source_sha256") == source_sha
                and (row.get("extra") or {}).get("variant") == point.variant
                and row.get("threads") == point.threads and row.get("seed") == point.seed
                and (row.get("extra") or {}).get("rep") == point.rep
                and (row.get("extra") or {}).get("sim_time_override_s") is None
                and row.get("config_hash") for row in rows
            )
            if not recorded:
                remaining.append(point)
        seconds = sum(estimate_wall_seconds(point, spec, cores) for point in remaining)
        total_runs += len(remaining)
        total_seconds += seconds
        lines.append(f"{name}: {len(remaining)} runs, {seconds / 3600:.4f} machine-hours")
    lines.append(f"TOTAL: {total_runs} runs, {total_seconds / 3600:.4f} machine-hours")
    return "\n".join(lines)


def _remote_campaign(host: str, main_host: str, experiment: str | None,
                     allow_dirty: bool, wait_seconds: float,
                     session: str | None = None, sim_time: float | None = None,
                     allow_non_main_host: bool = False) -> None:
    session = session or ("nosig-all" if experiment is None else f"nosig-{experiment.lower()}")
    args = ["--main-host", main_host]
    if experiment:
        args += ["--experiment", experiment]
    if allow_dirty:
        args.append("--allow-dirty")
    if allow_non_main_host:
        args.append("--allow-non-main-host")
    args += ["--wait-seconds", str(wait_seconds), "--foreground"]
    if sim_time is not None:
        args += ["--sim-time", str(sim_time)]
    python_command = shlex.join(["python3", "scripts/exp.py", *args])
    log_name = session.replace("/", "-")
    log_path = shlex.quote(f"logs/{log_name}.log")
    inner = (f'set -o pipefail && cd "$HOME/nosig" && mkdir -p logs && {python_command} '
             f"2>&1 | tee -a {log_path}")
    already_exists = shlex.quote(f"tmux session already exists: {session}")
    check = (f"if tmux has-session -t {shlex.quote(session)} 2>/dev/null; then "
             f"echo {already_exists} >&2; exit 2; fi")
    launch = shlex.join(["tmux", "new-session", "-d", "-s", session,
                         "bash -lc " + shlex.quote(inner)])
    remote_cmd = f'cd "$HOME" && {check} && {launch}'
    proc = subprocess.run(
        ["ssh", "-F", str(Path.home() / ".ssh" / "config"),
         "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "--", host, remote_cmd],
        capture_output=True, text=True,
    )
    if proc.returncode:
        raise RuntimeError(f"could not start remote campaign on {host}: {proc.stderr.strip()}")
    print(f"started tmux session {session!r} on {host} (log: ~/nosig/logs/{log_name}.log)")


def _local_tmux(session: str, argv: list[str]) -> None:
    script = Path(__file__).resolve()
    args = [value for value in argv if value not in {"--foreground"}]
    args += ["--foreground"]
    log_path = shlex.quote(str(ROOT / "logs" / f"{session.replace('/', '-')}.log"))
    inner = (f"set -o pipefail && cd {shlex.quote(str(ROOT))} && mkdir -p logs && "
             f"{shlex.join([sys.executable, str(script), *args])} "
             f"2>&1 | tee -a {log_path}")
    command = shlex.join(["bash", "-lc", inner])
    proc = subprocess.run(
        ["tmux", "new-session", "-d", "-s", session, command],
        capture_output=True, text=True,
    )
    if proc.returncode:
        raise RuntimeError(f"could not start tmux session {session}: {proc.stderr.strip()}")
    print(f"started tmux session {session!r} (log: {ROOT / 'logs' / (session + '.log')})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, default=DEFAULT_SPEC)
    parser.add_argument("--experiment", choices=[*read_spec().get("experiments", {}), "E6"])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--cores", type=int, help="physical core budget for an offline dry-run estimate")
    parser.add_argument("--calibration", type=Path, help="JSON calibration overrides for dry-run estimates")
    parser.add_argument("--sim-time", type=float, help="override run and placement-pilot horizon (seconds)")
    parser.add_argument("--allow-dirty", action="store_true")
    parser.add_argument("--allow-non-main-host", action="store_true",
                        help="permit traced E1/E2 runs on another host; timing grids remain main-host only")
    parser.add_argument("--process-existing-traces", action="store_true",
                        help="analyze existing E1/E2 repetition-1 traces without rerunning the simulator")
    parser.add_argument("--binary", type=Path, default=ROOT / "build" / "nosig")
    parser.add_argument("--raw-root", type=Path, default=ROOT / "results" / "raw")
    parser.add_argument("--analysis-root", type=Path, default=ROOT / "results" / "analysis")
    parser.add_argument("--wait-seconds", type=float, default=60.0)
    parser.add_argument("--main-host", help="override experiments.main_host")
    parser.add_argument("--shared-host-limits", metavar="LOAD,CORES,PCT",
                        help="run on a shared workstation: idle when the 1-minute load is below "
                             "LOAD, other users use fewer than CORES cores, and no other-user "
                             "process exceeds PCT percent of a core")
    parser.add_argument("--lscpu-host", help="read core count remotely for a dry-run plan")
    parser.add_argument("--remote-host", help="start this campaign in tmux on a synced remote checkout")
    parser.add_argument("--tmux-session", help="tmux session name for local or remote execution")
    parser.add_argument("--foreground", action="store_true",
                        help="run in the current terminal (normally campaigns use tmux)")
    args = parser.parse_args(argv)
    if args.shared_host_limits:
        global SHARED_HOST
        try:
            load, cores, percent = (float(x) for x in args.shared_host_limits.split(","))
        except ValueError:
            parser.error("--shared-host-limits expects LOAD,CORES,PCT")
        IDLE_LIMITS.update(load=load, external_cores=cores, external_process_percent=percent)
        SHARED_HOST = True
    spec = read_spec(args.spec)
    if args.calibration:
        if not args.dry_run:
            parser.error("--calibration is supported only with --dry-run")
        overrides = json.loads(args.calibration.read_text())
        spec["calibration"]["serial_wall_s"].update(overrides.pop("serial_wall_s", {}))
        spec["calibration"].update(overrides)
    main_host = args.main_host or spec.get("main_host")
    if not main_host:
        parser.error("experiments file must define main_host or pass --main-host")
    if args.allow_non_main_host and args.experiment not in {"E1", "E2"}:
        parser.error("--allow-non-main-host is only valid with --experiment E1 or E2")
    if args.process_existing_traces:
        if args.experiment not in {"E1", "E2"}:
            parser.error("--process-existing-traces requires --experiment E1 or E2")
        if args.remote_host:
            parser.error("run --process-existing-traces on the host that has the trace directories")
        if not args.foreground and not os.environ.get("TMUX"):
            session = args.tmux_session or f"nosig-process-{args.experiment.lower()}"
            _local_tmux(session, sys.argv[1:] if argv is None else argv)
            return 0
        processed, skipped = process_existing_traces(
            spec, args.experiment, args.analysis_root, args.binary.parent,
            main_host=main_host, raw_root=args.raw_root,
        )
        print(f"trace processing complete: processed {processed}, skipped {skipped}")
        return 0
    if args.dry_run:
        if args.remote_host and args.lscpu_host:
            parser.error("choose only one of --remote-host and --lscpu-host")
        target_host = args.remote_host or args.lscpu_host or main_host
        cores = args.cores if args.cores is not None else physical_cores(target_host)
        if cores < 1:
            parser.error("--cores must be positive")
        print(dry_run(spec, cores, args.raw_root, args.experiment, target_host,
                      args.analysis_root))
        return 0
    if args.lscpu_host:
        parser.error("--lscpu-host is supported only with --dry-run")
    if args.cores is not None:
        parser.error("--cores is supported only with --dry-run")
    if args.sim_time is not None and args.sim_time <= 0:
        parser.error("--sim-time must be positive")
    if args.remote_host:
        _remote_campaign(args.remote_host, main_host, args.experiment, args.allow_dirty,
                         args.wait_seconds, args.tmux_session, args.sim_time,
                         args.allow_non_main_host)
        return 0
    current_host = socket.gethostname().split(".", 1)[0]
    if current_host != main_host and not args.allow_non_main_host and not SHARED_HOST:
        parser.error(f"timing campaigns run on {main_host}; this host is {current_host}")
    if not args.foreground and not os.environ.get("TMUX"):
        session = args.tmux_session or ("nosig-all" if not args.experiment
                                        else f"nosig-{args.experiment.lower()}")
        _local_tmux(session, sys.argv[1:] if argv is None else argv)
        return 0
    cores = physical_cores()
    if not args.binary.exists():
        parser.error(f"nosig binary does not exist: {args.binary}")
    points = expand_points(spec, cores, args.experiment)
    try:
        validate_host_permission(points, current_host, main_host, args.allow_non_main_host)
    except ValueError as exc:
        parser.error(str(exc))
    done, skipped = run_campaign(
        points, spec, args.binary, args.raw_root, args.analysis_root,
        allow_dirty=args.allow_dirty, idle_wait_seconds=args.wait_seconds,
        sim_time=args.sim_time, non_main_host_allowed=args.allow_non_main_host,
        main_host=main_host,
    )
    print(f"campaign complete: appended {done}, skipped {skipped}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except CampaignInterrupted as exc:
        print(f"exp.py: {exc}", file=sys.stderr)
        raise SystemExit(1)
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(f"exp.py: {exc}", file=sys.stderr)
        raise SystemExit(1)
