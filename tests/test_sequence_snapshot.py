"""Integration checks against NoSig's actual frozen source-pair pilot output."""
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import random
import os
import sys
from collections import Counter

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("snapshot", ROOT / "scripts/sequence_snapshot.py")
snapshot_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(snapshot_module)
calendar_spec = importlib.util.spec_from_file_location("calendar_adapter", ROOT / "scripts/sequence_channel_calendar.py")
calendar_module = importlib.util.module_from_spec(calendar_spec)
calendar_spec.loader.exec_module(calendar_module)


class SnapshotTest(unittest.TestCase):
    def test_native_group_balance_and_seed_uniqueness_through_sixteen_ranks(self):
        for mode in ("memory", "direct"):
            for procs in (1, 2, 4, 8, 16):
                topology = snapshot_module.export_snapshot(ROOT/f"configs/rebuttal/S_{mode}_frozen.json", 1, procs, 0.1)
                for kind in ("QuantumRouter", "BSMNode"):
                    counts = [sum(node["group"] == rank and node["type"] == kind for node in topology["nodes"])
                              for rank in range(procs)]
                    self.assertLessEqual(max(counts)-min(counts), 1)
                self.assertEqual(len(topology["nodes"]), len({node["seed"] for node in topology["nodes"]}))

    @unittest.skipUnless(os.environ.get("SEQUENCE_MPI_TESTS"), "set SEQUENCE_MPI_TESTS=1 for native MPI consumption smoke test")
    def test_native_swapping_and_measurement_with_lossless_test_fixture(self):
        sys.path.insert(0, str(ROOT/"scripts"))
        import run_sequence_snapshot as runner
        python, mpi, server, _ = runner.validate_install(runner.environment_home())
        # This is deliberately a tiny, lossless correctness fixture, NEVER a
        # measured C144 workload or result row. Physical production inputs stay unchanged.
        for calendar in ("native", "interval"):
            topology = snapshot_module.export_snapshot(ROOT/"configs/rebuttal/S_memory_frozen.json",
                                                       1, 2, 1.0, calendar=calendar)
            manifest = topology["nosig_snapshot"]
            for node in topology["nodes"]:
                if node["type"] == "QuantumRouter":
                    node["memo_size"] = 4
            manifest["config"]["station"]["memories"] = 4
            manifest["config"]["station"]["t2_s"] = 10
            manifest["config"]["station"]["cutoff_ms"] = 1000
            demand = Counter()
            for request in manifest["requests"]:
                for i, node in enumerate(request["path"]):
                    demand[node] += 1 if i in (0, len(request["path"])-1) else 2
            for request in manifest["requests"]:
                request["memory_size"] = min(4//demand[node] for node in request["path"])
            for channel in topology["qchannels"]:
                channel["attenuation"] = 0
            topology["port"] = runner.reserve_port()
            with tempfile.TemporaryDirectory() as work:
                perf, _ = runner.run_one(topology, Path(work)/calendar, python, mpi, server, 120)
            self.assertGreater(sum(rank["delivered_pairs"] for rank in perf), 0)
            self.assertEqual(sorted(i for rank in perf for i in rank["accepted_requests"]), list(range(5)))
            self.assertGreater(sum(rank["qm_messages"].get("RUN", 0) for rank in perf), 0)
            self.assertTrue(all(sum(rank["station_measurements"].values()) == rank["delivered_halves"] for rank in perf))

    def test_interval_calendar_matches_native_lookup_with_out_of_order_bookings(self):
        rng = random.Random(123)
        intervals = calendar_module.OccupiedIntervals()
        occupied = set()
        now = 0
        for i in range(20000):
            if i % 23 == 0:
                now += rng.randrange(1, 20)
                occupied = {t for t in occupied if t > now}
                intervals.consume_through(now)
            requested = now + rng.randrange(1, 4000)
            native = requested
            while native in occupied:
                native += 1
            occupied.add(native)
            self.assertEqual(intervals.reserve(requested), native)

    def test_native_links_match_actual_nosig_pairing_and_budget(self):
        for mode in ("memory", "direct"):
            config = ROOT / f"configs/rebuttal/S_{mode}_frozen.json"
            for seed in (1, 7):
                with self.subTest(mode=mode, seed=seed), tempfile.TemporaryDirectory() as work:
                    out = Path(work)/"nosig.jsonl"
                    subprocess.run([str(ROOT/"build/nosig"), "--config", str(config),
                                    "--engine", "serial", "--store", "serial", "--seed", str(seed),
                                    "--sim-time", "0.1", "--pilot", "--out", str(out)], check=True)
                    row = json.loads(out.read_text())
                    self.assertEqual(sum(row["extra"]["station_measurements"]), row["metrics"]["counts"]["measured"])
                    topology = snapshot_module.export_snapshot(config, seed, 4, 0.1)
                    manifest = topology["nosig_snapshot"]
                    node_seeds = [node["seed"] for node in topology["nodes"]]
                    self.assertEqual(len(node_seeds), len(set(node_seeds)))
                    base = manifest["config"]["constellation"]["planes"]*manifest["config"]["constellation"]["sats_per_plane"]
                    expected = {tuple(sorted((c["a"]+base, c["b"]+base))) for c in manifest["chains"]}
                    actual = {(a, b) for a, b, count in row["extra"]["station_pair_counts"] if count}
                    self.assertEqual(expected, actual)
                    budget = {f"gs_{s['id']}": 0 for s in manifest["stations"]}
                    for req in manifest["requests"]:
                        for i, name in enumerate(req["path"]):
                            budget[name] += req["memory_size"]*(1 if i in (0, len(req["path"])-1) else 2)
                    self.assertTrue(all(n <= manifest["config"]["station"]["memories"] for n in budget.values()))
                    for channel, chain_side in zip(topology["qchannels"],
                                                   ((c, side) for c in manifest["chains"] for side in ("a", "b"))):
                        chain, side = chain_side
                        transmission = 10**(-channel["distance"]*channel["attenuation"]/10)
                        self.assertAlmostEqual(transmission, chain[f"eta_{side}"], places=14)

    def test_nosig_frozen_counts_invariant(self):
        for mode in ("memory", "direct"):
            with tempfile.TemporaryDirectory() as work:
                out = Path(work)/"runs.jsonl"
                for engine, threads in (("serial", 1), ("parallel", 1), ("parallel", 2), ("parallel", 4)):
                    subprocess.run([str(ROOT/"build/nosig"), "--config", str(ROOT/f"configs/rebuttal/S_{mode}_frozen.json"),
                                    "--engine", engine, "--store", "serial" if engine == "serial" else "orderfree",
                                    "--threads", str(threads), "--seed", "1",
                                    "--sim-time", "0.1", "--out", str(out)], check=True)
                rows = [json.loads(line) for line in out.read_text().splitlines()]
                for row in rows[1:]:
                    self.assertEqual(row["events"], rows[0]["events"])
                    self.assertEqual(row["metrics"]["counts"], rows[0]["metrics"]["counts"])


if __name__ == "__main__":
    unittest.main()
