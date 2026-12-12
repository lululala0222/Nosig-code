#!/usr/bin/env python3
"""Run the pinned Parallel SeQUeNCe linear and ring reference examples."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SEQ_DIR = ROOT / "third_party/SeQUeNCe-Parallel"
SEQ_COMMIT = "c976ce809b46b045e747ace68e8bca96783088db"
LINEAR_SIZE = 32
RING_SIZE = 32
LOOKAHEAD_PS = 500_000_000
LINEAR_STOP_S = 100.1
RING_STOP_S = 11
SERVER_IP = "127.0.0.1"


def physical_cores() -> int:
    try:
        output = subprocess.run(
            ["lscpu", "-p=CORE,SOCKET,ONLINE"], check=True,
            capture_output=True, text=True,
        ).stdout
        cores = set()
        for line in output.splitlines():
            if not line or line.startswith("#"):
                continue
            core, socket_id, online = line.split(",")[:3]
            if online != "N":
                cores.add((socket_id, core))
        if cores:
            return len(cores)
    except (OSError, subprocess.CalledProcessError, ValueError):
        pass
    return os.cpu_count() or 1


def parse_procs(value: str) -> list[int]:
    values = [int(item) for item in re.split(r"[\s,]+", value.strip()) if item]
    if not values or any(item < 1 for item in values):
        raise ValueError("--procs must contain one or more positive process counts")
    return list(dict.fromkeys(values))


def fnv1a64(payload: bytes) -> str:
    value = 0xCBF29CE484222325
    for byte in payload:
        value ^= byte
        value = (value * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return f"{value:016x}"


def canonical_hash(config: dict) -> str:
    encoded = json.dumps(config, sort_keys=True, separators=(",", ":")).encode()
    return fnv1a64(encoded)


def make_linear_config(path: Path, processes: int, port: int) -> dict:
    nodes = []
    qchannels = []
    node_names = []
    for router_id in range(LINEAR_SIZE):
        name = f"router_{router_id}"
        node_names.append(name)
        nodes.append({
            "name": name,
            "type": "QuantumRouter",
            "seed": router_id,
            "group": min(router_id * processes // LINEAR_SIZE, processes - 1),
            "memo_size": 50,
        })
    for edge_id in range(LINEAR_SIZE - 1):
        bsm_name = f"BSM_{edge_id}"
        node_names.append(bsm_name)
        nodes.append({
            "name": bsm_name,
            "type": "BSMNode",
            "seed": LINEAR_SIZE + edge_id,
            "group": min(edge_id * processes // (LINEAR_SIZE - 1), processes - 1),
        })
        for router_id in (edge_id, edge_id + 1):
            qchannels.append({
                "source": f"router_{router_id}",
                "destination": bsm_name,
                "attenuation": 0.0002,
                "distance": 1000,
            })

    cchannels = [
        {"source": src, "destination": dst, "distance": 20_000, "delay": 1_000_000_000}
        for src in node_names for dst in node_names if src != dst
    ]
    config = {
        "is_parallel": True,
        "stop_time": int(LINEAR_STOP_S * 1e12),
        "process_num": processes,
        "ip": SERVER_IP,
        "port": port,
        "lookahead": LOOKAHEAD_PS,
        "nodes": nodes,
        "qchannels": qchannels,
        "cchannels": cchannels,
    }
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return config


def reserve_port() -> int:
    with socket.socket() as sock:
        sock.bind((SERVER_IP, 0))
        return int(sock.getsockname()[1])


def server_command(kind: str, python: Path, port: int, processes: int,
                   run_dir: Path) -> list[str]:
    if kind == "cpp":
        executable = ROOT / "third_party/sequence-cpp-build/quantum_server_cpp"
        return [str(executable), SERVER_IP, str(port), str(processes), "KET",
                str(run_dir / "qm-server.json")]
    return [str(python), "-u", str(SEQ_DIR / "parallel/qm_server.py"),
            SERVER_IP, str(port), str(processes)]


def wait_server_ready(process: subprocess.Popen, log_path: Path, kind: str) -> None:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"quantum manager server exited ({process.returncode})")
        try:
            contents = log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            contents = ""
        if ("Listening at" in contents) or ("listening at:" in contents):
            return
        time.sleep(0.1)
    raise RuntimeError(f"{kind} quantum manager did not start listening within 20 seconds")


def run_one(topology: str, processes: int, rep: int, kind: str,
            python: Path, mpiexec: Path, run_dir: Path,
            nosig_git_hash: str, nosig_git_dirty: bool) -> tuple[dict, Path]:
    port = reserve_port()
    run_dir.mkdir(parents=True, exist_ok=True)
    log_dir = run_dir / "example-log"
    log_dir.mkdir()
    server_log = run_dir / "quantum-manager.log"
    server_out = server_log.open("w", encoding="utf-8")
    server = subprocess.Popen(
        server_command(kind, python, port, processes, run_dir),
        cwd=run_dir, env=os.environ.copy(), stdout=server_out,
        stderr=subprocess.STDOUT, text=True,
    )
    aborted = False
    try:
        wait_server_ready(server, server_log, kind)
        env = os.environ.copy()
        env["MPLCONFIGDIR"] = str(run_dir / "mpl-cache")
        env["PYTHONUNBUFFERED"] = "1"
        if topology == "linear":
            config_path = run_dir / "linear_32.json"
            config = make_linear_config(config_path, processes, port)
            command = [
                str(mpiexec), "-n", str(processes), str(python), "-u",
                str(ROOT / "scripts/sequence_linear_worker.py"),
                str(config_path), str(log_dir),
                str(SEQ_DIR / "parallel/example/linear_topo.py"),
            ]
            config_for_hash = dict(config)
            config_for_hash.pop("port", None)
            config_hash = canonical_hash(config_for_hash)
            config_file = "parallel/example/linear_topo.py + generated linear_32.json"
            sim_time_s = LINEAR_STOP_S
            lookahead_ns = LOOKAHEAD_PS // 1000
            perf_prefix = "linear_perf_"
        elif topology == "ring":
            command = [
                str(mpiexec), "-n", str(processes), str(python), "-u",
                str(ROOT / "scripts/sequence_ring_worker.py"),
                str(SEQ_DIR / "parallel/example/p_ring.py"), SERVER_IP,
                str(port), str(RING_SIZE), str(LOOKAHEAD_PS), str(RING_STOP_S), str(log_dir),
            ]
            config_for_hash = {
                "topology": "ring", "size": RING_SIZE,
                "lookahead_ps": LOOKAHEAD_PS, "stop_time_s": RING_STOP_S,
                "process_num": processes,
            }
            config_hash = canonical_hash(config_for_hash)
            config_file = "parallel/example/p_ring.py"
            sim_time_s = RING_STOP_S
            lookahead_ns = LOOKAHEAD_PS // 1000
            perf_prefix = "perf_"
        else:
            raise ValueError(f"unknown topology: {topology}")

        mpi_log = run_dir / "mpi.log"
        with mpi_log.open("w", encoding="utf-8") as output:
            completed = subprocess.run(
                command, cwd=SEQ_DIR / "parallel/example", env=env,
                stdout=output, stderr=subprocess.STDOUT, check=False,
            )
        if completed.returncode:
            tail = mpi_log.read_text(encoding="utf-8", errors="replace")[-5000:]
            raise RuntimeError(f"MPI example exited {completed.returncode}; log {mpi_log}:\n{tail}")

        perf_paths = sorted(log_dir.glob(f"{perf_prefix}*.json"))
        if len(perf_paths) != processes:
            raise RuntimeError(
                f"expected {processes} {perf_prefix}*.json files, found {len(perf_paths)}; "
                f"MPI log: {mpi_log}"
            )
        perf = [json.loads(path.read_text(encoding="utf-8")) for path in perf_paths]
        if topology == "linear":
            event_counts = [int(item.get("event_counter", 0)) for item in perf]
        else:
            event_counts = [int(item.get("run_counter", 0)) for item in perf]
        wall_s = max(float(item["execution_time"]) for item in perf)
        setup_s = max(float(item.get("prepare_time", 0.0)) for item in perf)
        windows = sum(int(item.get("sync_counter", 0)) for item in perf)
        row = {
            "schema": 1,
            "git_hash": nosig_git_hash,
            "git_dirty": nosig_git_dirty or bool(subprocess.run(
                ["git", "-C", str(SEQ_DIR), "diff", "--quiet", "HEAD", "--"], check=False
            ).returncode),
            "config_name": f"{topology}_{LINEAR_SIZE if topology == 'linear' else RING_SIZE}",
            "config_hash": config_hash,
            "config_file": config_file,
            "mode": "parallel-reference",
            "engine": "sequence-parallel",
            "store": kind,
            "sched": "mpi",
            "obs": "deferred",
            "threads": processes,
            "pinned": False,
            "seed": 1,
            "sim_time_s": sim_time_s,
            "wall_s": wall_s,
            "setup_s": setup_s,
            "events": sum(event_counts),
            "windows": windows,
            "lookahead_ns": lookahead_ns,
            "phase_s": {},
            "metrics": {"counts": {}, "outcomes": {}, "derived": {}},
            "extra": {
                "experiment": "E0",
                "variant": f"sequence-parallel/{kind}/mpi/deferred",
                "rep": rep,
                "sequence_git_hash": SEQ_COMMIT,
                "nosig_git_hash": nosig_git_hash,
                "nosig_git_dirty": nosig_git_dirty,
                "quantum_manager": kind,
                "topology": topology,
                "topology_size": LINEAR_SIZE if topology == "linear" else RING_SIZE,
                "rank_event_counts": event_counts,
                "rank_sync_counts": [int(item.get("sync_counter", 0)) for item in perf],
                "rank_performance": perf,
                "events_per_s": sum(event_counts) / wall_s if wall_s else 0.0,
            },
            "hostname": socket.gethostname().split(".")[0],
            "compiler": "GNU C++" if kind == "cpp" else "Python",
            "compiler_flags": "-O3 -DNDEBUG" if kind == "cpp" else "Python interpreter default",
            "build_type": "Release",
            "tsan": False,
        }
        return row, mpi_log
    except BaseException:
        aborted = True
        if server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
        raise
    finally:
        if server.poll() is None:
            try:
                server.wait(timeout=60)
            except subprocess.TimeoutExpired:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()
                raise RuntimeError(f"quantum manager failed to exit; see {server_log}")
        server_out.close()
        if not aborted and server.returncode not in (0, None):
            tail = server_log.read_text(encoding="utf-8", errors="replace")[-5000:]
            raise RuntimeError(f"quantum manager exited {server.returncode}:\n{tail}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--procs", default="1 2 4 8 16")
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--server-kind", choices=("auto", "cpp", "python"), default="auto")
    args = parser.parse_args()
    if args.reps < 1:
        parser.error("--reps must be positive")

    try:
        requested = parse_procs(args.procs)
    except ValueError as exc:
        parser.error(str(exc))
    cores = physical_cores()
    processes = [n for n in requested if n <= cores]
    if not processes:
        parser.error(f"none of the requested process counts fit {cores} physical cores")
    omitted = [n for n in requested if n > cores]
    if omitted:
        print(f"capping requested MPI counts {omitted} at {cores} physical cores", file=sys.stderr)

    python = ROOT / "third_party/sequence-venv/bin/python"
    mpiexec = ROOT / "third_party/sequence-venv/bin/mpiexec"
    cpp = ROOT / "third_party/sequence-cpp-build/quantum_server_cpp"
    if not python.is_file() or not mpiexec.is_file():
        parser.error("run scripts/setup_sequence.sh first")
    marker = ROOT / "third_party/sequence-venv/quantum-manager-kind"
    if args.server_kind == "auto":
        kind = marker.read_text(encoding="utf-8").strip() if marker.is_file() \
            else ("cpp" if cpp.is_file() else "python")
    else:
        kind = args.server_kind
    if kind == "cpp" and not cpp.is_file():
        parser.error("C++ quantum manager is not built; use --server-kind python")

    host = socket.gethostname().split(".")[0]
    nosig_git_hash = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], check=True,
        capture_output=True, text=True,
    ).stdout.strip()
    runner_paths = [
        "scripts/setup_sequence.sh", "scripts/run_sequence.sh", "scripts/run_sequence.py",
        "scripts/sequence_linear_worker.py", "scripts/sequence_ring_worker.py",
    ]
    nosig_git_dirty = bool(subprocess.run(
        ["git", "-C", str(ROOT), "status", "--porcelain", "--untracked-files=normal",
         "--", *runner_paths], check=True, capture_output=True, text=True,
    ).stdout.strip())
    output = args.out or ROOT / "results/raw/e0" / f"{host}.jsonl"
    if not output.is_absolute():
        output = ROOT / output
    output.parent.mkdir(parents=True, exist_ok=True)
    existing_keys = set()
    if output.exists():
        for line_number, line in enumerate(output.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("engine") != "sequence-parallel":
                raise RuntimeError(f"unexpected non-E0 row at {output}:{line_number}")
            if row.get("extra", {}).get("sequence_git_hash") != SEQ_COMMIT:
                raise RuntimeError(f"different SeQUeNCe commit already exists in {output}")
            if row.get("git_hash") != nosig_git_hash:
                raise RuntimeError(f"different nosig revision already exists in {output}")
            if row.get("store") != kind:
                raise RuntimeError(f"different quantum-manager kind already exists in {output}")
            existing_keys.add((row.get("config_name"), row.get("threads"),
                               row.get("extra", {}).get("rep")))

    runtime_dir = ROOT / "third_party/sequence-venv/.e0-runs"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["MPLCONFIGDIR"] = str(ROOT / "third_party/sequence-venv/.matplotlib-cache")
    os.environ.update(env)

    suite = [(topology, n, rep)
             for topology in ("linear", "ring")
             for n in processes
             for rep in range(1, args.reps + 1)]
    for topology, n, rep in suite:
        config_name = f"{topology}_{LINEAR_SIZE if topology == 'linear' else RING_SIZE}"
        key = (config_name, n, rep)
        if key in existing_keys:
            print(f"skip existing {config_name} MPI={n} rep={rep}")
            continue
        work = Path(tempfile.mkdtemp(prefix=f"{config_name}-p{n}-r{rep}-", dir=runtime_dir))
        print(f"run {config_name}: MPI={n}, rep={rep}, manager={kind}", flush=True)
        try:
            row, log_path = run_one(
                topology, n, rep, kind, python, mpiexec, work,
                nosig_git_hash, nosig_git_dirty,
            )
            with output.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            existing_keys.add(key)
            print(f"  {row['wall_s']:.6f}s, events={row['events']} -> {output}", flush=True)
            shutil.rmtree(work, ignore_errors=True)
        except BaseException as exc:
            print(f"failed {config_name} MPI={n} rep={rep}; logs at {work}", file=sys.stderr)
            print(str(exc), file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
