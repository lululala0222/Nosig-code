#!/usr/bin/env python3
"""Run the v7 five-repetition matched memory timing campaign on gpu4."""
import argparse
import hashlib
import json
import math
import os
import socket
import subprocess
from datetime import datetime, timezone
from pathlib import Path

CONFIGS = ("S_memory", "L_memory_15s", "M_memory")


def sha(path):
    return hashlib.file_digest(path.open("rb"), "sha256").hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def append(path, row):
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, separators=(",", ":")) + "\n")


def cpu_representatives():
    cores = {}
    for cpu in sorted(os.sched_getaffinity(0)):
        topo = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
        pair = tuple(int((topo / key).read_text()) for key in ("physical_package_id", "core_id"))
        cores.setdefault(pair, cpu)
    return [cores[key] for key in sorted(cores)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    checkout, out = args.checkout.resolve(), args.out.resolve()
    import sys
    sys.path.insert(0, str(checkout / "scripts"))
    from exp import check_idle, sample_external_cpu, wait_for_run_slot, wait_until_idle

    if socket.gethostname().split(".")[0] != "gpu4":
        raise SystemExit("campaign requires gpu4")
    out.mkdir(parents=True, exist_ok=True)
    timing = out / "gpu4.jsonl"
    if timing.exists():
        raise SystemExit(f"refusing to start over an existing campaign: {timing}")
    idle_log = out / "idle.jsonl"
    cpus = cpu_representatives()
    if len(cpus) != 16:
        raise SystemExit(f"campaign requires 16 physical cores, got {cpus}")

    binary = checkout / "build" / "nosig"
    binary_hash = sha(binary)
    git_hash = subprocess.check_output(["git", "-C", checkout, "rev-parse", "HEAD"], text=True).strip()
    machine = subprocess.check_output(["lscpu"], text=True)
    manifest = {
        "commit": git_hash, "binary_sha256": binary_hash, "hostname": socket.gethostname(),
        "cpu_list": cpus, "lscpu": machine, "seed": 1, "observation": "deferred",
        "build_command": "NOSIG_BUILD_JOBS=4 scripts/build.sh release",
        "python": sys.version, "cmake": subprocess.check_output(["cmake", "--version"], text=True),
        "execution_order": "C144, C1584, C528; alternating Serial-first and parallel-first",
        "repetitions_per_engine": 5, "started_utc": now(),
        "config_sha256": {name: sha(checkout / "configs" / f"{name}.json") for name in CONFIGS},
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")

    wait_until_idle(30, sidecar=idle_log, context="matched-memory startup")
    order = 0
    for name in CONFIGS:
        config = checkout / "configs" / f"{name}.json"
        expected = json.loads(config.read_text())
        counts = None
        for rep in range(1, 6):
            engines = ("serial", "parallel") if rep % 2 else ("parallel", "serial")
            for engine in engines:
                order += 1
                n = 1 if engine == "serial" else 16
                mask = cpus[:n]
                command = [
                    "taskset", "-c", ",".join(map(str, mask)), str(binary), "--config", str(config),
                    "--engine", engine, "--store", "serial" if n == 1 else "orderfree",
                    "--threads", str(n), "--seed", "1", "--obs", "deferred",
                ]
                if n != 1:
                    command.extend(["--sched", "dynamic"])
                context = f"{name} {engine} rep={rep}"
                idle = wait_for_run_slot(30, context, check_idle, sample_external_cpu, idle_log)
                print(f"START {order}/30 {context}", flush=True)
                started = now()
                run = subprocess.run(command, cwd=checkout, text=True, capture_output=True)
                if run.returncode:
                    append(out / "failed.jsonl", dict(command=command, rep=rep, order=order,
                                                     stderr=run.stderr, stdout=run.stdout))
                    raise SystemExit(run.stderr)
                row = json.loads(run.stdout)
                row["extra"].update(experiment="E3M_MATCHED", rep=rep, execution_order=order,
                                    command=command, affinity_cpus=mask, binary_sha256=binary_hash,
                                    config_source_sha256=manifest["config_sha256"][name],
                                    started_utc=started, ended_utc=now(), pre_run_idle=idle)
                # Retain the result before checking it. A failed check stops the cohort.
                append(timing, row)
                protocol_counts = row["events"], row["metrics"]["counts"], row["config_hash"]
                if counts is None:
                    counts = protocol_counts
                if (counts != protocol_counts or row["obs"] != "deferred" or
                        row["extra"]["delivery_time_reads"] != 0 or row["git_hash"] != git_hash or
                        row["git_dirty"] or row["tsan"] or row["build_type"] != "Release" or
                        row["mode"] != "memory" or row["sim_time_s"] != expected["sim_time_s"] or
                        row["seed"] != 1 or row["threads"] != n or not math.isfinite(row["wall_s"]) or
                        row["wall_s"] <= 0 or
                        (n != 1 and (not row["pinned"] or row["extra"]["cpus"] != mask))):
                    raise SystemExit(f"invalid timed row at {context}")
                print(f"DONE {order}/30 {context} wall={row['wall_s']:.6f}s", flush=True)
    (out / "complete").write_text(now() + "\n")


if __name__ == "__main__":
    main()
