#!/usr/bin/env python3
"""Run the frozen satellite approximation with native MPI and C++ quantum manager."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time

from run_sequence import parse_procs, reserve_port, wait_server_ready, fnv1a64
from sequence_snapshot import ROOT, SEQ_COMMIT, export_snapshot, snapshot_hash


def environment_home() -> Path:
    if os.environ.get("SEQUENCE_HOME"):
        return Path(os.environ["SEQUENCE_HOME"]).resolve()
    if (ROOT / "third_party/sequence-venv/bin/python").exists():
        return ROOT
    return ROOT.parent / "nosig-p9"

def affinity_cpus() -> list[int]:
    """Choose one allowed logical CPU per physical core as NoSig does."""
    physical = {}
    for cpu in sorted(os.sched_getaffinity(0)):
        topology = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
        key = tuple(int((topology / name).read_text()) for name in ("physical_package_id", "core_id"))
        physical.setdefault(key, cpu)
    return [physical[key] for key in sorted(physical)]


def validate_install(home: Path) -> tuple[Path, Path, Path, str]:
    source = home / "third_party/SeQUeNCe-Parallel"
    python = home / "third_party/sequence-venv/bin/python"
    mpi = home / "third_party/sequence-venv/bin/mpiexec"
    server = home / "third_party/sequence-cpp-build/quantum_server_cpp"
    for executable in (python, mpi, server):
        if not executable.is_file():
            raise RuntimeError(f"missing {executable}; run scripts/setup_sequence.sh (C++ manager required)")
    commit = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    if commit != SEQ_COMMIT:
        raise RuntimeError(f"expected SeQUeNCe {SEQ_COMMIT}, found {commit}")
    subprocess.run(["git", "-C", str(source), "diff", "--exit-code", "HEAD", "--"], check=True,
                   stdout=subprocess.DEVNULL)
    # The P9 venv is a wheel install. Check that the imported Python sources
    # actually match the pinned checkout instead of merely trusting HEAD.
    check = """
import hashlib, pathlib, sys, sequence, psequence
root = pathlib.Path(sys.argv[1])
for module, relative in ((sequence, 'sequence'), (psequence, 'parallel/src')):
    installed = pathlib.Path(module.__file__).parent
    for path in (root / relative).rglob('*.py'):
        other = installed / path.relative_to(root / relative)
        if not other.is_file() or other.read_bytes() != path.read_bytes():
            raise RuntimeError(f'installed source mismatch: {other} versus {path}')
"""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    subprocess.run([str(python), "-c", check, str(source)], check=True, env=env)
    return python, mpi, server, hashlib.sha256(server.read_bytes()).hexdigest()


def run_one(snapshot: dict, work: Path, python: Path, mpi: Path, server_exe: Path,
            timeout: float, cpus: list[int] | None = None) -> tuple[list[dict], float]:
    work.mkdir(parents=True)
    snapshot_path = work / "snapshot.json"
    snapshot_path.write_text(json.dumps(snapshot, indent=2)+"\n")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1",
               MPLCONFIGDIR=str(work / "mpl-cache"), OPENBLAS_NUM_THREADS="1",
               OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
    processes = snapshot["process_num"]
    taskset = []
    mpi_binding = []
    if cpus is not None:
        if len(cpus) != processes or not set(cpus) <= os.sched_getaffinity(0):
            raise ValueError("native run needs one allowed CPU per MPI rank")
        cpu_list = ",".join(map(str, cpus))
        taskset = ["taskset", "-c", cpu_list]
        mpi_binding = ["-bind-to", "none"]
        env["SEQUENCE_SNAPSHOT_RANK_CPUS"] = cpu_list
    else:
        env.pop("SEQUENCE_SNAPSHOT_RANK_CPUS", None)
    server_log = work / "quantum-manager.log"
    with server_log.open("w") as server_output:
        server = subprocess.Popen([*taskset, str(server_exe), snapshot["ip"], str(snapshot["port"]),
                                   str(processes), "KET", str(work / "qm-server.json")],
                                  cwd=work, env=env, stdout=server_output, stderr=subprocess.STDOUT)
        try:
            wait_server_ready(server, server_log, "cpp")
            command = [*taskset, str(mpi), *mpi_binding, "-n", str(processes), str(python), "-u",
                       str(ROOT / "scripts/sequence_snapshot_worker.py"), str(snapshot_path), str(work)]
            tick = time.perf_counter()
            with (work / "mpi.log").open("w") as log:
                mpi_job = subprocess.Popen(command, cwd=work, env=env, stdout=log,
                                            stderr=subprocess.STDOUT, start_new_session=True)
                try:
                    returncode = mpi_job.wait(timeout=timeout)
                except BaseException:
                    # Terminate only the process group created for this run,
                    # including ranks if the launcher has not reaped them yet.
                    try:
                        os.killpg(mpi_job.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    try:
                        mpi_job.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        os.killpg(mpi_job.pid, signal.SIGKILL)
                        mpi_job.wait()
                    raise
            end_to_end = time.perf_counter()-tick
            if returncode:
                raise RuntimeError(f"MPI exited {returncode}:\n{(work / 'mpi.log').read_text()[-6000:]}")
            server.wait(timeout=30)
            if server.returncode:
                raise RuntimeError(f"C++ manager exited {server.returncode}: {server_log.read_text()[-3000:]}")
            perf = [json.loads((work / f"rank-{rank}.json").read_text()) for rank in range(processes)]
            return perf, end_to_end
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()


def main(argv=None, *, result_metadata=None, skip_runs=frozenset()) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "configs/rebuttal/S_memory_frozen.json")
    parser.add_argument("--procs", default="1 2 4 8 16")
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--sim-time", type=float, default=0.1)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--sequence-home", type=Path, default=environment_home())
    parser.add_argument("--timeout", type=float, default=3600)
    parser.add_argument("--calendar", choices=("interval", "native"), default="interval")
    parser.add_argument("--partition", choices=("round-robin", "contiguous"), default="round-robin")
    parser.add_argument("--keep-going", action="store_true", help="record failures in a sidecar and try remaining cases")
    parser.add_argument("--limit-affinity", action="store_true",
                        help="bind ranks to distinct permitted cores and share that mask with the manager")
    parser.add_argument("--run-dir", type=Path, default=ROOT / "logs/sequence-snapshot")
    parser.add_argument("--rep-start", type=int, default=1)
    args = parser.parse_args(argv)
    procs = parse_procs(args.procs)
    if args.reps < 1 or args.rep_start < 1 or not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--reps, --rep-start and --timeout must be positive, with a finite timeout")
    cpus = affinity_cpus()
    if max(procs) > len(cpus):
        parser.error(f"requested MPI count exceeds the {len(cpus)} physical cores in the current affinity")
    args.out = args.out.resolve()
    python, mpi, server, server_sha = validate_install(args.sequence_home.resolve())
    revision = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    adapter_files = [ROOT / "scripts" / name for name in
                     ("sequence_snapshot.py", "sequence_snapshot_worker.py", "run_sequence_snapshot.py",
                      "sequence_channel_calendar.py")]
    dirty = bool(subprocess.check_output(
        ["git", "-C", str(ROOT), "status", "--porcelain", "--", "src", "tools", "scripts",
         "configs", "cmake", "CMakeLists.txt"], text=True).strip())
    adapter_sha = hashlib.sha256(b"".join(p.read_bytes() for p in adapter_files)).hexdigest()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    runtime = args.run_dir.resolve()
    runtime.mkdir(parents=True, exist_ok=True)
    failed = False
    for processes in procs:
        reps = [rep for rep in range(args.rep_start, args.rep_start + args.reps)
                if (processes, rep) not in skip_runs]
        if not reps:
            continue
        snapshot = export_snapshot(args.config.resolve(), args.seed, processes, args.sim_time,
                                   calendar=args.calendar, partition=args.partition)
        manifest = snapshot["nosig_snapshot"]
        identity = snapshot_hash(snapshot)
        for rep in reps:
            snapshot["port"] = reserve_port()
            work = Path(tempfile.mkdtemp(prefix=f"{args.config.stem}-p{processes}-r{rep}-", dir=runtime))
            # run_one creates the directory to make accidental reuse an error.
            work.rmdir()
            print(f"run {args.config.stem} MPI={processes} rep={rep} horizon={args.sim_time}s logs={work}", flush=True)
            try:
                perf, end_to_end = run_one(snapshot, work, python, mpi, server, args.timeout,
                                          cpus[:processes] if args.limit_affinity else None)
            except Exception as error:
                failed = True
                failure = {"timestamp": datetime.now(timezone.utc).isoformat(), "status": "failed",
                           "engine": "sequence-parallel", "config_name": manifest["config"]["name"],
                           "threads": processes, "rep": rep, "sim_time_s": args.sim_time,
                           "seed": args.seed, "partition": args.partition, "channel_calendar": args.calendar,
                           "sequence_git_hash": SEQ_COMMIT, "adapter_sha256": adapter_sha,
                           "snapshot_sha256": identity, "run_dir": str(work), "error": str(error),
                           **(result_metadata or {})}
                failures = args.out.with_suffix(".failures.jsonl")
                with failures.open("a") as output:
                    output.write(json.dumps(failure, sort_keys=True)+"\n")
                print(f"FAILED; retained logs {work}; failure record {failures}: {error}", file=sys.stderr, flush=True)
                if not args.keep_going:
                    return 1
                continue
            pairs = sum(p["delivered_pairs"] for p in perf)
            halves = sum(p["delivered_halves"] for p in perf)
            accepted = sorted(i for p in perf for i in p["accepted_requests"])
            if accepted != list(range(len(manifest["requests"]))):
                raise RuntimeError(f"not all requests accepted: {accepted}; logs {work}")
            wall = max(p["wall_s"] for p in perf)
            events = sum(p["events"] for p in perf)
            measurements = {name: count for rank in perf for name, count in rank["station_measurements"].items()}
            station_measurements = [measurements[f"gs_{station['id']}"] for station in manifest["stations"]]
            if sum(station_measurements) != halves:
                raise RuntimeError(f"station measurements do not match native measured halves; logs {work}")
            row = {"schema": 1, "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "git_hash": revision, "git_dirty": dirty, "hostname": socket.gethostname().split(".")[0],
                   "compiler": "Python + upstream C++ manager", "compiler_flags": "upstream Release C++ manager",
                   "build_type": "Release", "tsan": False, "config_name": manifest["config"]["name"],
                   "config_hash": fnv1a64(identity.encode()), "config_file": str(args.config.resolve()),
                   "mode": manifest["config"]["mode"], "engine": "sequence-parallel", "store": "cpp",
                   "sched": "mpi-groups", "obs": "protocol-metadata", "threads": processes, "pinned": args.limit_affinity,
                   "seed": args.seed, "sim_time_s": args.sim_time, "wall_s": wall,
                   "setup_s": max(p["setup_s"] for p in perf), "events": events,
                   "windows": max(p["windows"] for p in perf), "lookahead_ns": snapshot["lookahead"]//1000,
                   "phase_s": {}, "metrics": {"counts": {}, "outcomes": {}, "derived": {}},
                   "extra": {"experiment": "rebuttal-satellite-snapshot", "rep": rep,
                             "sequence_git_hash": SEQ_COMMIT, "quantum_manager": "cpp",
                             "channel_calendar": args.calendar,
                             "partition": args.partition,
                             "snapshot_mapping_version": manifest["mapping_version"],
                             "diagnostic_stack_dumps": bool(os.environ.get("SEQUENCE_DEBUG_TRACE")),
                             "quantum_manager_sha256": server_sha, "quantum_manager_formalism": "KET",
                             "quantum_manager_extra_processes": 1, "adapter_sha256": adapter_sha,
                             "snapshot_sha256": identity,
                             "snapshot_file_sha256": hashlib.sha256((work / "snapshot.json").read_bytes()).hexdigest(),
                             "snapshot_file": str(work / "snapshot.json"), "rank_performance": perf,
                             "delivered_pairs": pairs, "delivered_halves": halves,
                             "station_measurements": station_measurements,
                             "cpu_budget": cpus[:processes] if args.limit_affinity else None,
                             "fidelity_protocol_mean": sum(p["fidelity_sum"] for p in perf)/pairs if pairs else None,
                             "accepted_requests": accepted, "request_start_s": manifest["request_start_ps"]/1e12,
                             "end_to_end_s": end_to_end, "events_per_s": events/wall,
                             "source_config_hash": manifest["config_hash"],
                             "config_source_sha256": manifest["config_source_sha256"],
                             "fraction_of_10s": args.sim_time/10, "active_source_chains": len(manifest["chains"]),
                             "memory_slots_per_station": manifest["config"]["station"]["memories"]}}
            row["extra"].update(result_metadata or {})
            with args.out.open("a") as output:
                output.write(json.dumps(row, sort_keys=True, separators=(",", ":"))+"\n")
                output.flush()
                os.fsync(output.fileno())
            print(f"  wall={wall:.6f}s events={events} delivered={pairs} -> {args.out}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
