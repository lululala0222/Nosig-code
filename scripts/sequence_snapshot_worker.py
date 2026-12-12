#!/usr/bin/env python3
"""Native ParallelRouterNetTopo workload adapter; no upstream files are edited."""
from __future__ import annotations

import argparse
from collections import Counter
import faulthandler
import json
import os
from pathlib import Path
import time

from mpi4py import MPI
from psequence.p_router_net_topo import ParallelRouterNetTopo
from psequence.quantum_manager_client import QuantumManagerClient
from sequence.app.request_app import RequestApp
from sequence.components.circuit import Circuit
from sequence_channel_calendar import install_interval_calendar


class SnapshotApp(RequestApp):
    """RequestApp with multiple reservations, BBM92 consumption, and counters."""
    def __init__(self, node, manifest):
        super().__init__(node)
        self.manifest = manifest
        self.delivered_pairs = 0
        self.delivered_halves = 0
        self.fidelity_sum = 0.0
        self.accepted = []
        self.rejected = []
        self.by_request = Counter()

    def get_reservation_result(self, reservation, result):
        request = self.manifest["requests"][reservation.identity]
        if not result:
            self.rejected.append(reservation.identity)
            raise RuntimeError(f"snapshot reservation {reservation.identity} rejected")
        if reservation.path != request["path"]:
            raise RuntimeError(f"native routing changed path: {reservation.path} != {request['path']}")
        self.accepted.append(reservation.identity)
        self.schedule_reservation(reservation)

    def get_memory(self, info):
        if info.state != "ENTANGLED" or info.index not in self.memo_to_reservation:
            return
        reservation = self.memo_to_reservation[info.index]
        request = self.manifest["requests"][reservation.identity]
        if not request["consume"] or info.remote_node not in (reservation.initiator, reservation.responder):
            return
        if info.fidelity < reservation.fidelity:
            return
        # Both end nodes measure and release their local memory. Fidelity here
        # is native protocol bookkeeping, not a density-matrix oracle read.
        self.delivered_halves += 1
        if self.node.name == reservation.initiator:
            self.delivered_pairs += 1
            self.fidelity_sum += info.fidelity
            self.by_request[reservation.identity] += 1
        generator = self.node.get_generator()
        basis = int(generator.integers(2))
        sample = float(generator.random())
        circuit = Circuit(1)
        if basis:
            circuit.h(0)
        circuit.measure(0)
        outcome = self.node.timeline.quantum_manager.run_circuit(circuit, [info.memory.qstate_key], sample)
        # Consume the same detector-error parameter; QBER is not compared across
        # unlike protocol models and the outcome is not used for decisions.
        flip = generator.random() < self.manifest["config"]["station"]["e_det"]
        self.last_measurement = int(outcome[info.memory.qstate_key]) ^ int(flip)
        self.node.resource_manager.update(None, info.memory, "RAW")


def configure_router(router, manifest):
    cfg = manifest["config"]
    memory = router.get_component_by_name(router.memo_arr_name)
    t2 = cfg["station"]["t2_s"]
    cutoff = cfg["station"]["cutoff_ms"]*1e-3
    coherence = t2 if t2 > 0 else cutoff
    if cutoff <= 0 or cutoff > coherence:
        raise ValueError("snapshot adapter requires 0 < cutoff <= T2 (or disabled T2)")
    for key, value in {"raw_fidelity": cfg["source"]["f0"], "frequency": cfg["source"]["rate_hz"],
                       "efficiency": 1.0, "coherence_time": coherence,
                       "cutoff_ratio": cutoff/coherence, "decoherence_rate": 1/coherence}.items():
        memory.update_memory_params(key, value)
    # update_memory_params does not update the photon encoding dictionary.
    for slot in memory:
        slot.encoding["raw_fidelity"] = cfg["source"]["f0"]
    protocol = router.network_manager.protocol_stack[1]
    protocol.set_swapping_success_rate(cfg["station"]["p_swap"])
    protocol.set_swapping_degradation(1.0)
    routing = router.network_manager.protocol_stack[0]
    native_push = routing.push

    def push(dst, msg, next_hop=None):
        # REQUEST follows the snapshot's explicit station path. APPROVE and
        # REJECT already use the next hop in the native reservation history.
        if dst is not None:
            path = manifest["requests"][msg.reservation.identity]["path"]
            if path[-1] != dst:
                raise RuntimeError(f"unexpected destination {dst} for snapshot path {path}")
            native_push(None, msg, next_hop=path[path.index(router.name) + 1])
        else:
            native_push(dst, msg, next_hop=next_hop)

    routing.push = push
    native_create_rules = protocol.create_rules

    def create_rules(path, reservation):
        request = manifest["requests"][reservation.identity]
        # Native default has one middle per neighbor. Bind each native rule to
        # its reservation's own satellite chain, preserving parallel links.
        saved = dict(router.map_to_middle_node)
        try:
            for a, b, middle in zip(request["path"], request["path"][1:], request["middles"]):
                if router.name == a:
                    router.map_to_middle_node[b] = middle
                elif router.name == b:
                    router.map_to_middle_node[a] = middle
            return native_create_rules(path, reservation)
        finally:
            router.map_to_middle_node.clear()
            router.map_to_middle_node.update(saved)

    protocol.create_rules = create_rules


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("output_dir", type=Path)
    args = parser.parse_args()
    if os.environ.get("SEQUENCE_DEBUG_TRACE"):
        faulthandler.dump_traceback_later(60, repeat=True)
    snapshot = json.loads(args.snapshot.read_text())
    manifest = snapshot["nosig_snapshot"]
    if not hasattr(QuantumManagerClient, "get_active_formalism"):
        QuantumManagerClient.get_active_formalism = lambda self: self.formalism
    rank_cpus = os.environ.get("SEQUENCE_SNAPSHOT_RANK_CPUS")
    if rank_cpus:
        cpus = [int(cpu) for cpu in rank_cpus.split(",")]
        if set(cpus) != os.sched_getaffinity(0):
            raise RuntimeError("MPI rank did not inherit the requested CPU mask")
        os.sched_setaffinity(0, {cpus[MPI.COMM_WORLD.Get_rank()]})
    tick = time.perf_counter()
    topo = ParallelRouterNetTopo(str(args.snapshot))
    tl = topo.get_timeline()
    # Exported distances remain physical slant ranges. The native channel
    # defaults to fiber speed; change its public parameter to vacuum c before init.
    for channel in topo.qchannels:
        channel.light_speed = 299_792_458 / 1e12
        channel.frequency = manifest["config"]["source"]["rate_hz"]
        if manifest["channel_calendar"] == "interval":
            install_interval_calendar(channel)
    apps = []
    for router in topo.get_nodes_by_type("QuantumRouter"):
        configure_router(router, manifest)
        apps.append(SnapshotApp(router, manifest))
    # eta already includes detector loss; avoid applying an extra 0.9 factor.
    for node in topo.get_nodes_by_type("BSMNode"):
        bsm = node.get_component_by_name(node.name + ".BSM")
        bsm.update_detectors_params("efficiency", 1.0)
        bsm.update_detectors_params("count_rate", manifest["config"]["source"]["rate_hz"])
    for app in apps:
        for request in manifest["requests"]:
            if app.node.name == request["path"][0]:
                app.node.reserve_net_resource(request["path"][-1], manifest["request_start_ps"],
                                              snapshot["stop_time"], request["memory_size"],
                                              0.5, identity=request["identity"])
    tl.init()
    # Native Barrett-Kok requires both emission times on their channel time-bin
    # grids. Asymmetric raw ps slants need not differ by a whole 1 GHz bin.
    # Use NoSig's exact ns-rounded propagation times (whole 1000 ps bins).
    photon_delays = {(f"gs_{chain[side]}", chain["middle"]): chain[f"delay_{side}_ns"]*1000
                     for chain in manifest["chains"] for side in ("a", "b")}
    for channel in topo.qchannels:
        channel.delay = photon_delays[(channel.sender.name, channel.receiver)]
    setup_s = time.perf_counter() - tick
    print(f"rank={tl.id} setup_s={setup_s:.6f} run begins", flush=True)
    MPI.COMM_WORLD.Barrier()
    tick = time.perf_counter()
    tl.run()
    elapsed = time.perf_counter() - tick
    print(f"rank={tl.id} wall_s={elapsed:.6f} events={tl.run_counter}", flush=True)
    MPI.COMM_WORLD.Barrier()
    tl.quantum_manager.disconnect_from_server()
    result = {"rank": tl.id, "wall_s": elapsed, "setup_s": setup_s, "events": tl.run_counter,
              "cpu_affinity": sorted(os.sched_getaffinity(0)),
              "station_measurements": {app.node.name: app.delivered_halves for app in apps},
              "windows": tl.sync_counter, "scheduled": tl.schedule_counter,
              "exchanged": tl.exchange_counter, "computing_s": tl.computing_time,
              "communication_s": tl.communication_time, "qm_io_s": tl.quantum_manager.io_time,
              "qm_calls": tl.quantum_manager.client_call_counter,
              "qm_messages": dict(tl.quantum_manager.type_counter),
              "delivered_pairs": sum(app.delivered_pairs for app in apps),
              "delivered_halves": sum(app.delivered_halves for app in apps),
              "fidelity_sum": sum(app.fidelity_sum for app in apps),
              "accepted_requests": [i for app in apps for i in app.accepted],
              "rejected_requests": [i for app in apps for i in app.rejected],
              "deliveries_by_request": {str(i): sum(app.by_request[i] for app in apps)
                                        for i in range(len(manifest["requests"]))}}
    (args.output_dir / f"rank-{tl.id}.json").write_text(json.dumps(result, indent=2)+"\n")
    if os.environ.get("SEQUENCE_DEBUG_TRACE"):
        faulthandler.cancel_dump_traceback_later()


if __name__ == "__main__":
    main()
