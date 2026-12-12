#!/usr/bin/env python3
"""Export exact NoSig t=0 geometry into a native Parallel SeQUeNCe topology.

Requires build/nosig-snapshot (scripts/build.sh release). The JSON contains both
the native topology and a `nosig_snapshot` manifest consumed by our worker.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SEQ_COMMIT = "c976ce809b46b045e747ace68e8bca96783088db"


def export_snapshot(config: Path, seed: int, procs: int, sim_time: float | None,
                    port: int = 0, exporter: Path = ROOT / "build/nosig-snapshot",
                    calendar: str = "interval", partition: str = "round-robin") -> dict:
    if procs < 1 or seed < 0:
        raise ValueError("process count must be positive and seed nonnegative")
    raw = json.loads(subprocess.check_output([str(exporter), str(config), str(seed)], text=True))
    cfg = raw["config"]
    horizon = cfg["sim_time_s"] if sim_time is None else sim_time
    if not math.isfinite(horizon) or horizon <= 0:
        raise ValueError("simulation horizon must be positive and finite")
    chains = raw["chains"]
    # One native BSM has exactly two router endpoints, so each source chain gets
    # its own BSM node. Retain parallel links rather than silently overwriting one.
    for chain in chains:
        chain["middle"] = f"sat_{chain['satellite']}_chain_{chain['chain']}"
    requests = []
    if cfg["mode"] == "direct":
        for chain in chains:
            requests.append({"path": [chain["a"], chain["b"]],
                             "middles": [chain["middle"]], "consume": True})
    else:
        by_sat = defaultdict(list)
        for chain in chains:
            by_sat[chain["satellite"]].append(chain)
        for links in by_sat.values():
            # K=2 in C144. Every pair of leaves is eligible when K is larger;
            # reservations share the physical station memory budget below.
            if len(links) > 1:
                for i, left in enumerate(links):
                    for right in links[i+1:]:
                        requests.append({"path": [left["b"], left["a"], right["b"]],
                                         "middles": [left["middle"], right["middle"]], "consume": True})
            else:
                link = links[0]
                # A lone branch still attempts entanglement and occupies memory
                # until cutoff, as in NoSig; it is not a delivered two-hop pair.
                requests.append({"path": [link["a"], link["b"]],
                                 "middles": [link["middle"]], "consume": False})
    demand = Counter()
    for req in requests:
        demand.update({station: (1 if i in (0, len(req["path"])-1) else 2)
                       for i, station in enumerate(req["path"])})
    memories = cfg["station"]["memories"]
    for identity, req in enumerate(requests):
        req["identity"] = identity
        req["memory_size"] = min(memories // demand[station] for station in req["path"])
        if req["memory_size"] < 1:
            raise ValueError("insufficient configured station memories for all snapshot requests")
        req["path"] = [f"gs_{station}" for station in req["path"]]

    nstation = len(raw["stations"])
    nodes = [{"name": f"gs_{s['id']}", "type": "QuantumRouter", "memo_size": memories,
              "seed": seed + s["lp"],
              "group": min(s["id"]*procs//nstation, procs-1)} for s in raw["stations"]]
    nodes += [{"name": chain["middle"], "type": "BSMNode",
               "seed": seed + cfg["constellation"]["planes"]*cfg["constellation"]["sats_per_plane"] + nstation + i,
               "group": min(i*procs//max(1, len(chains)), procs-1)} for i, chain in enumerate(chains)]
    if partition == "round-robin":
        for i, node in enumerate(nodes[:nstation]):
            node["group"] = i % procs
        for i, node in enumerate(nodes[nstation:]):
            node["group"] = i % procs
    elif partition != "contiguous":
        raise ValueError("partition must be round-robin or contiguous")
    qchannels, cchannels = [], []
    # All ground-to-ground channels use our exact ns-rounded fiber delays.
    for a in range(nstation):
        for b in range(nstation):
            if a != b:
                cchannels.append({"source": f"gs_{a}", "destination": f"gs_{b}",
                                  "distance": 0, "delay": raw["fiber_delay_ns"][a][b]*1000})
    for chain in chains:
        for side in ("a", "b"):
            eta, distance = chain[f"eta_{side}"], chain[f"slant_{side}_m"]
            if not 0 < eta <= 1:
                raise ValueError("native optical channel cannot represent zero-transmission contact")
            router = f"gs_{chain[side]}"
            qchannels.append({"source": router, "destination": chain["middle"],
                              "distance": distance, "attenuation": -10*math.log10(eta)/distance})
            for source, dest in ((router, chain["middle"]), (chain["middle"], router)):
                cchannels.append({"source": source, "destination": dest, "distance": distance,
                                  "delay": chain[f"delay_{side}_ns"]*1000})
    # Strongest safe constant lookahead for this static topology. Both quantum
    # and classical native protocols send cross-process messages in direct mode.
    delays = [c["delay"] for c in cchannels]
    lookahead = min(delays) if delays else raw["lookahead_ns"]*1000
    # Reservation REQUEST/APPROVE must complete before the requested start time.
    path_roundtrips = [2*sum(raw["fiber_delay_ns"][int(a[3:])][int(b[3:])]*1000
                           for a, b in zip(r["path"], r["path"][1:])) for r in requests]
    start_ps = max(path_roundtrips, default=0) + lookahead
    if horizon*1e12 <= start_ps:
        raise ValueError(f"horizon must exceed reservation setup interval {start_ps/1e12:.6f}s")
    raw.update({"requests": requests, "request_start_ps": start_ps, "sim_time_s": horizon,
                "sequence_git_hash": SEQ_COMMIT,
                "config_source_sha256": hashlib.sha256(config.read_bytes()).hexdigest(),
                "snapshot_time_s": 0, "mapping_version": 2, "channel_calendar": calendar,
                "partition": partition})
    return {"is_parallel": True, "process_num": procs, "ip": "127.0.0.1", "port": port,
            "stop_time": round(horizon*1e12), "lookahead": lookahead,
            "nodes": nodes, "qchannels": qchannels, "cchannels": cchannels, "nosig_snapshot": raw}


def snapshot_hash(snapshot: dict) -> str:
    # Runtime TCP port is deliberately excluded; groups and process count remain.
    payload = dict(snapshot)
    payload.pop("port", None)
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--procs", type=int, default=1)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--sim-time", type=float)
    parser.add_argument("--exporter", type=Path, default=ROOT / "build/nosig-snapshot")
    parser.add_argument("--calendar", choices=("interval", "native"), default="interval")
    parser.add_argument("--partition", choices=("round-robin", "contiguous"), default="round-robin")
    args = parser.parse_args()
    snapshot = export_snapshot(args.config, args.seed, args.procs, args.sim_time,
                               exporter=args.exporter, calendar=args.calendar, partition=args.partition)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(snapshot, indent=2) + "\n")
    print(f"{args.out}: {len(snapshot['nodes'])} nodes, {len(snapshot['qchannels'])} quantum channels, "
          f"{len(snapshot['nosig_snapshot']['requests'])} requests; sha256={snapshot_hash(snapshot)}")


if __name__ == "__main__":
    main()
