#!/usr/bin/env python3
"""Run the three E17 arms on a common host, affinity mask, seed and horizon."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import socket
import subprocess
import tempfile

from run_sequence_snapshot import affinity_cpus, environment_home, main as snapshot_main
from sequence_snapshot import ROOT

ARMS = ("dynamic", "sequence", "frozen")
SCENARIOS = ("S_memory", "S_direct", "M_memory")
COUNTS = (1, 2, 4, 8, 16)


def append_nosig_row(source, destination, **metadata):
    lines = source.read_text().splitlines()
    if len(lines) != 1:
        raise RuntimeError(f"expected one NoSig row in {source}")
    row = json.loads(lines[0])
    row["extra"].update(metadata)
    with destination.open("a") as output:
        output.write(json.dumps(row, separators=(",", ":")) + "\n")


def freeze(config, horizon, directory):
    data = json.loads(config.read_text())
    data["name"] += "_frozen"
    data.setdefault("contact", {})["step_s"] = horizon
    path = directory / f"{data['name']}.json"
    path.write_text(json.dumps(data, indent=2) + "\n")
    return path


def run_nosig(args, scenario, arm, config, directory, output, cpus, core_counts):
    for engine, workers in [("serial", 1), *[("parallel", count) for count in core_counts]]:
        engines = ["--engine", engine, "--threads", str(workers)]
        if engine == "parallel":
            engines += ["--store", "orderfree", "--sched", "dynamic"]
        reps = list(range(1, args.reps + 1))
        if engine == "serial":
            reps.append(None)
        for rep in reps:
            if (scenario, engine, workers, rep) in args.completed[arm]:
                continue
            pilot = rep is None
            label = "pilot" if pilot else f"{engine}-{workers}-r{rep}"
            staged = directory / f"{arm}-{label}.jsonl"
            allowed = cpus[:workers]
            command = ["taskset", "-c", ",".join(map(str, allowed)), str(ROOT / "build/nosig"),
                       "--config", str(config), "--sim-time", str(args.horizon), "--seed", str(args.seed),
                       "--out", str(staged), *engines]
            if pilot:
                command.append("--pilot")
            print(f"{scenario} {arm} {label} cores={allowed}", flush=True)
            subprocess.run(command, cwd=ROOT, check=True)
            append_nosig_row(staged, output, experiment="E17", campaign=args.campaign, scenario=scenario,
                             arm=arm, purpose="accuracy" if pilot else "timing",
                             suite_workers=args.host_cores, suite_reps=args.reps,
                             rep=rep, cpu_budget=allowed)


def run_sequence(args, scenario, config, directory, output, counts, reps, rep_start=1, gate=False):
    completed = {(workers, rep) for name, engine, workers, rep in args.completed["sequence"]
                 if name == scenario}
    planned = {(workers, rep) for workers in counts for rep in range(rep_start, rep_start + reps)}
    if planned <= completed:
        return True
    command = [
        "--config", str(config),
        "--sim-time", str(args.horizon), "--seed", str(args.seed), "--out", str(output),
        "--procs", " ".join(map(str, counts)), "--reps", str(reps), "--rep-start", str(rep_start),
        "--sequence-home", str(args.sequence_home), "--limit-affinity", "--keep-going",
        "--timeout", str(args.m_limit if gate else args.timeout), "--run-dir", str(directory / "native"),
    ]
    metadata = dict(experiment="E17", campaign=args.campaign, scenario=scenario, arm="sequence",
                    purpose="timing", suite_workers=args.host_cores, suite_reps=args.reps)
    return snapshot_main(command, result_metadata=metadata, skip_runs=completed) == 0


def completed_runs(args, arm, path, cpus, hostname, revision):
    completed = set()
    if not path.exists():
        return completed
    with path.open() as rows:
        for line in rows:
            if not line.strip():
                continue
            row = json.loads(line)
            extra = row.get("extra", {})
            if extra.get("campaign") != args.campaign:
                continue
            if not args.resume:
                raise ValueError(f"{path} already contains campaign {args.campaign}; use --resume or a new ID")
            expected = (hostname, revision, args.seed, args.horizon, arm, args.host_cores, args.reps)
            actual = (row["hostname"].split(".")[0], row["git_hash"], row["seed"], row["sim_time_s"],
                      extra["arm"], extra["suite_workers"], extra["suite_reps"])
            case = (extra["scenario"], row["engine"], row["threads"], extra["rep"])
            if (extra.get("experiment") != "E17" or actual != expected or case in completed
                    or extra["cpu_budget"] != cpus[:row["threads"]]):
                raise ValueError(f"cannot resume incompatible or duplicated E17 case {case} in {path}")
            completed.add(case)
    return completed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host-cores", type=int, default=16)
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--horizon", type=float, required=True)
    parser.add_argument("--scenarios", default="S_memory S_direct")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--campaign", default=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ"))
    parser.add_argument("--resume", action="store_true", help="retry cases missing from the same campaign")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "results/raw/e17")
    for arm in ARMS:
        parser.add_argument(f"--{arm}-out", type=Path)
    parser.add_argument("--work-dir", type=Path, default=ROOT / "logs/psq-compare")
    parser.add_argument("--sequence-home", type=Path, default=environment_home())
    parser.add_argument("--timeout", type=float, default=14400, help="per native run, seconds")
    parser.add_argument("--m-limit", type=float, default=1800, help="C528 one-rank admission wall limit, seconds")
    args = parser.parse_args()
    scenarios = args.scenarios.split()
    if not scenarios or len(set(scenarios)) != len(scenarios) or set(scenarios) - set(SCENARIOS):
        parser.error(f"--scenarios must list distinct entries from {', '.join(SCENARIOS)}")
    if not all(math.isfinite(v) and v > 0 for v in (args.horizon, args.timeout, args.m_limit)):
        parser.error("horizon and time limits must be finite and positive")
    if args.reps < 1 or not 0 <= args.seed < 2**64:
        parser.error("reps must be positive and seed an unsigned 64-bit integer")
    allowed = affinity_cpus()
    if args.host_cores not in COUNTS or args.host_cores > len(allowed):
        parser.error(f"--host-cores must be in {COUNTS} and fit the {len(allowed)} allowed physical cores")
    cpus = allowed[:args.host_cores]
    os.sched_setaffinity(0, cpus)
    core_counts = [count for count in COUNTS if count <= args.host_cores]
    args.sequence_home = args.sequence_home.resolve()
    if not all((ROOT / "build" / name).is_file() for name in ("nosig", "nosig-snapshot")):
        parser.error("build NoSig and nosig-snapshot with scripts/build.sh release")
    hostname = socket.gethostname().split(".")[0]
    outputs = {arm: (getattr(args, f"{arm}_out") or args.out_dir / f"{hostname}-{arm}.jsonl").resolve()
               for arm in ARMS}
    if len(set(outputs.values())) != len(ARMS):
        parser.error("arm outputs must be distinct files")
    revision = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    try:
        args.completed = {arm: completed_runs(args, arm, path, cpus, hostname, revision)
                          for arm, path in outputs.items()}
    except (KeyError, ValueError) as error:
        parser.error(str(error))
    for path in outputs.values():
        path.parent.mkdir(parents=True, exist_ok=True)
    args.work_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="e17-", dir=args.work_dir.resolve()))
    print(f"campaign={args.campaign} host={hostname} cpus={cpus} horizon={args.horizon}s work={work}", flush=True)
    failed = False
    for scenario in scenarios:
        directory = work / scenario
        directory.mkdir()
        dynamic = ROOT / "configs" / f"{scenario}.json"
        frozen = freeze(dynamic, args.horizon, directory)
        if scenario == "M_memory":
            try:
                admitted = run_sequence(args, scenario, frozen, directory, outputs["sequence"], [1], 1, gate=True)
            except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
                print(f"C528 admission failed before a native row: {error}", flush=True)
                admitted = False
            if not admitted:
                print(f"Skipping C528: no successful one-rank admission within {args.m_limit:g}s", flush=True)
                continue
        run_nosig(args, scenario, "dynamic", dynamic, directory, outputs["dynamic"], cpus, core_counts)
        run_nosig(args, scenario, "frozen", frozen, directory, outputs["frozen"], cpus, [args.host_cores])
        if scenario == "M_memory":
            if args.reps > 1:
                failed |= not run_sequence(args, scenario, frozen, directory, outputs["sequence"],
                                           [1], args.reps - 1, rep_start=2)
            if len(core_counts) > 1:
                failed |= not run_sequence(args, scenario, frozen, directory, outputs["sequence"],
                                           core_counts[1:], args.reps)
        else:
            failed |= not run_sequence(args, scenario, frozen, directory, outputs["sequence"], core_counts, args.reps)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
