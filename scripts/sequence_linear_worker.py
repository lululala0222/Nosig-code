#!/usr/bin/env python3
"""Run the pinned upstream linear example with its parallel topology class.

The upstream linear_topo.py entry point names a missing linear_32.json file and
imports the serial RouterNetTopo class. This small adapter supplies a generated
32-router parallel config and swaps in SeQUeNCe's own ParallelRouterNetTopo at
runtime; no upstream files are modified.
"""

from __future__ import annotations

import argparse
import importlib.util
from pathlib import Path

from sequence.topology.node import QuantumRouter
from psequence.p_router_net_topo import ParallelRouterNetTopo
from psequence.quantum_manager_client import QuantumManagerClient


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("config", type=Path)
    parser.add_argument("log_dir", type=Path)
    parser.add_argument("upstream_example", type=Path)
    args = parser.parse_args()

    spec = importlib.util.spec_from_file_location("sequence_parallel_linear_topo",
                                                   args.upstream_example)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load upstream example {args.upstream_example}")
    if not hasattr(QuantumRouter, "memory_array"):
        QuantumRouter.memory_array = property(
            lambda self: self.get_component_by_name(self.memo_arr_name))
    if not hasattr(QuantumManagerClient, "get_active_formalism"):
        QuantumManagerClient.get_active_formalism = lambda self: self.formalism
    upstream = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(upstream)
    upstream.RouterNetTopo = ParallelRouterNetTopo
    upstream.main(
        str(args.config), "router_0", "router_31", 100e12, 100.1e12,
        50, 0.9, str(args.log_dir),
    )


if __name__ == "__main__":
    main()
