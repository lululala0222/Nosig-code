#!/usr/bin/env python3
"""Run SeQUeNCe's ring example with a compatibility alias for its current API."""

from __future__ import annotations

import argparse
import runpy
import sys
from pathlib import Path

import psequence.quantum_manager_server as parallel_qm_server
from sequence.topology.node import QuantumRouter
from psequence.quantum_manager_client import QuantumManagerClient


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("upstream_example", type=Path)
    parser.add_argument("ip")
    parser.add_argument("port", type=int)
    parser.add_argument("ring_size", type=int)
    parser.add_argument("lookahead", type=int)
    parser.add_argument("stop_time", type=int)
    parser.add_argument("log_dir", type=Path)
    args = parser.parse_args()

    if not hasattr(QuantumRouter, "memory_array"):
        QuantumRouter.memory_array = property(
            lambda self: self.get_component_by_name(self.memo_arr_name))
    if not hasattr(QuantumManagerClient, "get_active_formalism"):
        QuantumManagerClient.get_active_formalism = lambda self: self.formalism
    # The example's CLI imports these validators from a module moved into
    # psequence when the base SeQUeNCe package was migrated.
    sys.modules["sequence.kernel.quantum_manager_server"] = parallel_qm_server
    sys.argv = [
        str(args.upstream_example), args.ip, str(args.port),
        str(args.ring_size), str(args.lookahead), str(args.stop_time),
        str(args.log_dir),
    ]
    runpy.run_path(str(args.upstream_example), run_name="__main__")


if __name__ == "__main__":
    main()
