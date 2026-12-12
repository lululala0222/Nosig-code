#!/usr/bin/env python3
"""E1/E2 trace disk safety, processing, host policy, and resume behavior."""

from __future__ import annotations

import json
import csv
import gzip
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import exp


class E1FixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.binary = exp.ROOT / "build" / "nosig"

    def spec(self) -> dict:
        return exp.read_spec()

    def point(self, experiment: str = "E1", config: str = "configs/S_direct.json",
              trace: bool = True) -> exp.Point:
        return exp.Point(experiment, config, "serial", "serial", "none", "deferred",
                         1, 1, 1, trace)

    @staticmethod
    def idle(_pids):
        return True, "test owns the benchmark lock"

    @staticmethod
    def sampler():
        return {"external_cpu_cores": 0.0, "max_external_process_core_percent": 0.0,
                "external_process_count": 0, "sample_seconds": 0.0}

    @staticmethod
    def disk_free(_path):
        return SimpleNamespace(total=200_000_000_000, used=1_000_000_000,
                               free=199_000_000_000)

    def test_disk_guard_refuses_before_creating_outputs(self):
        point = self.point()
        with tempfile.TemporaryDirectory(prefix="nosig-e1fix-disk-") as temp:
            root = Path(temp)
            raw, analysis = root / "raw", root / "analysis"
            with self.assertRaisesRegex(RuntimeError, "needs at least"):
                exp.run_campaign([point], self.spec(), self.binary, raw, analysis,
                                 idle_checker=self.idle, process_sampler=self.sampler,
                                 sim_time=0.002,
                                 disk_usage=lambda _path: SimpleNamespace(free=29_000_000_000))
            self.assertFalse(raw.exists())
            self.assertFalse(analysis.exists())

    def test_existing_trace_processing_uses_disk_guard(self):
        point = self.point()
        with tempfile.TemporaryDirectory(prefix="nosig-e1fix-existing-guard-") as temp:
            analysis = Path(temp) / "analysis"
            trace_dir = exp._trace_dir(analysis, point)
            trace_dir.mkdir(parents=True)
            (trace_dir / "trace.json").write_text(json.dumps({"seed": point.seed}))
            with self.assertRaisesRegex(RuntimeError, "needs at least"):
                exp.process_existing_traces(
                    self.spec(), "E1", analysis, exp.ROOT / "build", main_host="gpu4",
                    raw_root=Path(temp) / "raw",
                    disk_usage=lambda _path: SimpleNamespace(free=29_000_000_000),
                )
            self.assertTrue((trace_dir / "trace.json").is_file())

    def test_successful_trace_is_analyzed_then_raw_operations_removed(self):
        self.assertTrue(self.binary.is_file(), "scripts/check.sh builds Release before this test")
        self.assertTrue((exp.ROOT / "build" / "strict_bound").is_file())
        point = self.point()
        with tempfile.TemporaryDirectory(prefix="nosig-e1fix-success-") as temp:
            root = Path(temp)
            raw, analysis = root / "raw", root / "analysis"
            result = exp.run_campaign(
                [point], self.spec(), self.binary, raw, analysis, allow_dirty=True,
                idle_checker=self.idle, process_sampler=self.sampler, sim_time=0.002,
                non_main_host_allowed=True, main_host="gpu4", disk_usage=self.disk_free,
            )
            self.assertEqual(result, (1, 0))
            products = exp.trace_product_paths(analysis, point)
            self.assertTrue(all(path.is_file() and path.stat().st_size > 0
                                for path in products.values()))
            manifest_path = exp.trace_manifest_path(analysis, point)
            manifest = json.loads(manifest_path.read_text())
            self.assertTrue(manifest["allow_non_main_host"])
            self.assertTrue(manifest["trace_complete"], manifest["trace_warnings"])
            result_file = exp.result_path(raw, "E1")
            row = json.loads(result_file.read_text().splitlines()[0])
            self.assertTrue(row["extra"]["allow_non_main_host"])
            self.assertEqual(row["extra"]["main_host"], "gpu4")
            trace_dir = Path(row["extra"]["trace_dir"])
            if not trace_dir.is_absolute():
                trace_dir = exp.ROOT / trace_dir
            self.assertTrue((trace_dir / "trace.json").is_file())
            self.assertFalse((trace_dir / "ops.csv.gz").exists())
            self.assertFalse(any(p.is_file() and p.stat().st_size > 200_000_000
                                 for p in trace_dir.rglob("*")))

            with mock.patch.object(exp, "preflight",
                                   side_effect=AssertionError("completed point was rerun")), \
                    mock.patch.object(exp, "_run_watched",
                                      side_effect=AssertionError("completed point was rerun")):
                self.assertEqual(exp.run_campaign(
                    [point], self.spec(), self.binary, raw, analysis,
                    idle_checker=self.idle, process_sampler=self.sampler,
                    sim_time=0.002, disk_usage=self.disk_free,
                ), (0, 1))
            self.assertEqual(len(result_file.read_text().splitlines()), 1)

            manifest["seed"] = 2
            manifest_path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(RuntimeError, "seed"):
                exp.run_campaign([point], self.spec(), self.binary, raw, analysis,
                                 idle_checker=self.idle, process_sampler=self.sampler,
                                 sim_time=0.002, disk_usage=self.disk_free)
            manifest["seed"] = point.seed
            manifest["config_hash"] = "mismatched-config"
            manifest_path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(RuntimeError, "config hash"):
                exp.run_campaign([point], self.spec(), self.binary, raw, analysis,
                                 idle_checker=self.idle, process_sampler=self.sampler,
                                 sim_time=0.002, disk_usage=self.disk_free)

    def test_failed_simulator_run_removes_partial_trace(self):
        point = self.point()
        with tempfile.TemporaryDirectory(prefix="nosig-e1fix-failure-") as temp:
            root = Path(temp)
            raw, analysis = root / "raw", root / "analysis"

            def failing_trace_run(command, trace_dir, _spec, _point, **kwargs):
                trace_dir.mkdir(parents=True, exist_ok=True)
                (trace_dir / "ops.csv.gz").write_bytes(b"partial")
                return subprocess.CompletedProcess(command, 1, "", "injected simulator failure")

            with mock.patch.object(exp, "_run_watched", side_effect=failing_trace_run):
                with self.assertRaisesRegex(RuntimeError, "partial trace removed"):
                    exp.run_campaign(
                        [point], self.spec(), self.binary, raw, analysis, allow_dirty=True,
                        idle_checker=self.idle, process_sampler=self.sampler,
                        sim_time=0.002, disk_usage=self.disk_free,
                    )
            self.assertFalse(list((analysis / "traces").rglob("ops.csv.gz")))
            self.assertFalse(list(raw.rglob("*.jsonl")))

    def test_spec_rejects_traces_with_repeated_runs(self):
        with tempfile.TemporaryDirectory(prefix="nosig-e1fix-spec-") as temp:
            path = Path(temp) / "bad.json"
            path.write_text(json.dumps({"experiments": {
                "E1": {"trace": True, "repetitions": 2}}}))
            with self.assertRaisesRegex(ValueError, "traced points must run once"):
                exp.read_spec(path)

    def test_e2_intermediate_compacts_to_sparse_100ms_heatmap(self):
        with tempfile.TemporaryDirectory(prefix="nosig-e1fix-e2-compact-") as temp:
            root = Path(temp)
            source, target = root / "E2_M_long.csv", root / "heatmap.csv.gz"
            fields = ("scenario", "rep", "thread_count", "bin", "lp", "region", "events")
            with source.open("w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=fields)
                writer.writeheader()
                for threads, bin_id, lp, region, events in (
                        (8, 0, 1, "A", 99), (16, 0, 1, "A", 2),
                        (16, 1, 1, "A", 3), (16, 9, 2, "B", 1),
                        (16, 10, 1, "A", 5)):
                    writer.writerow({"scenario": "C144", "rep": 7,
                                     "thread_count": threads, "bin": bin_id,
                                     "lp": lp, "region": region, "events": events})
            exp._compact_e2_heatmap(source, target)
            with gzip.open(target, "rt", newline="", encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual([(int(row["bin"]), int(row["lp"]), int(row["events"]))
                              for row in rows], [(0, 1, 5), (0, 2, 1), (1, 1, 5)])
            self.assertEqual({row["scenario"] for row in rows}, {"C144"})
            self.assertEqual({int(row["rep"]) for row in rows}, {7})
            self.assertEqual({int(row["thread_count"]) for row in rows}, {16})
            empty = root / "empty.csv"
            empty.write_text(",".join(fields) + "\n")
            with self.assertRaisesRegex(RuntimeError, "no data rows"):
                exp._compact_e2_heatmap(empty, root / "empty.csv.gz")

    @staticmethod
    def fake_binary(root: Path, marker: Path) -> Path:
        path = root / "fake-nosig"
        path.write_text(
            "#!/usr/bin/env python3\n"
            "import pathlib,sys,time\n"
            "args=sys.argv\n"
            f"marker=pathlib.Path({str(marker)!r})\n"
            "if '--trace' in args:\n"
            " d=pathlib.Path(args[args.index('--trace')+1]); d.mkdir(parents=True,exist_ok=True)\n"
            " (d/'ops.csv.gz').write_bytes(b'partial trace')\n"
            " marker.write_text('running')\n"
            " time.sleep(120)\n"
            "sys.exit(1)\n",
            encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return path

    def test_disk_watchdog_kills_midrun_and_removes_trace(self):
        point = self.point()
        with tempfile.TemporaryDirectory(prefix="nosig-e1fix-watchdog-") as temp:
            root = Path(temp)
            marker = root / "running"
            binary = self.fake_binary(root, marker)
            calls = 0

            def drops_midrun(_path):
                nonlocal calls
                calls += 1
                free = 100_000_000_000 if calls <= 5 else 29_000_000_000
                return SimpleNamespace(total=200_000_000_000, used=200_000_000_000-free,
                                       free=free)

            with mock.patch.object(exp, "preflight", return_value={"git_hash": "test-build"}), \
                    mock.patch.object(exp, "physical_cores", return_value=2), \
                    mock.patch.object(exp, "cpu_model", return_value="test"):
                with self.assertRaisesRegex(exp.TraceWatchdogError, "watchdog.*below 30 GB"):
                    exp.run_campaign(
                        [point], self.spec(), binary, root / "raw", root / "analysis",
                        idle_checker=self.idle, process_sampler=self.sampler, sim_time=0.002,
                        non_main_host_allowed=True, main_host="gpu4", disk_usage=drops_midrun,
                        poll_seconds=0.02,
                    )
            self.assertTrue(marker.is_file())
            marker.unlink()
            self.assertFalse(list((root / "analysis" / "traces").rglob("ops.csv.gz")))
            self.assertFalse(list((root / "analysis" / "traces").rglob("trace.json")))
            self.assertFalse(list((root / "analysis").glob("nosig-e1-analysis-*")))
            self.assertFalse(list((root / "raw").rglob("*.jsonl")))

    def test_disk_watchdog_kills_analysis_child_and_removes_staging(self):
        with tempfile.TemporaryDirectory(prefix="nosig-e1fix-analysis-watchdog-") as temp:
            root = Path(temp)
            point = self.point()
            analysis = root / "analysis"
            trace_dir = exp._trace_dir(analysis, point)
            trace_dir.mkdir(parents=True)
            (trace_dir / "trace.json").write_text(json.dumps({
                "seed": point.seed, "config_hash": "test-config", "sim_time_ns": 10,
                "ops_end_ns": 10, "lookahead_ns": 1, "num_lps": 2,
            }))
            marker = root / "analyzing"
            tools = root / "tools"
            tools.mkdir()
            analyzer = tools / "strict_bound"
            analyzer.write_text(
                "#!/usr/bin/env python3\n"
                "import pathlib,time\n"
                f"pathlib.Path({str(marker)!r}).write_text('running')\n"
                "time.sleep(120)\n",
                encoding="utf-8")
            analyzer.chmod(analyzer.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            calls = 0

            def drops_during_analysis(_path):
                nonlocal calls
                calls += 1
                free = 100_000_000_000 if calls <= 3 else 29_000_000_000
                return SimpleNamespace(free=free)

            with self.assertRaisesRegex(exp.TraceWatchdogError, "watchdog.*below 30 GB"):
                exp.process_trace_products(
                    trace_dir, point, analysis, "source-sha", tools,
                    main_host="gpu4", host="gpu1", spec=self.spec(), owned_trace=True,
                    disk_usage=drops_during_analysis, poll_seconds=0.02,
                )
            self.assertTrue(marker.is_file())
            marker.unlink()
            self.assertFalse(trace_dir.exists())
            self.assertFalse(list(analysis.glob("nosig-e1-analysis-*")))
            self.assertFalse(any(path.name.endswith(".tmp") for path in analysis.rglob("*")))

    def test_sigterm_during_traced_run_kills_child_and_cleans_partial_trace(self):
        self.assertTrue(self.binary.is_file())
        with tempfile.TemporaryDirectory(prefix="nosig-e1fix-sigterm-") as temp:
            root = Path(temp)
            marker = root / "running"
            binary = self.fake_binary(root, marker)
            script = (
                "import sys; from pathlib import Path; from types import SimpleNamespace; "
                f"sys.path.insert(0,{str(exp.ROOT / 'scripts')!r}); import exp; "
                "exp.preflight=lambda *a,**k:{'git_hash':'test-build'}; "
                "exp.physical_cores=lambda *a:2; exp.cpu_model=lambda:'test'; "
                f"p=exp.Point('E1','configs/S_direct.json','serial','serial','none','deferred',1,1,1,True); "
                f"exp.run_campaign([p],exp.read_spec(),Path({str(binary)!r}),"
                f"Path({str(root / 'raw')!r}),Path({str(root / 'analysis')!r}),allow_dirty=True,"
                "idle_checker=lambda p:(True,'test'),"
                "process_sampler=lambda:{'external_cpu_cores':0,'max_external_process_core_percent':0,"
                "'external_process_count':0,'sample_seconds':0},sim_time=0.002,"
                "non_main_host_allowed=True,main_host='gpu4',"
                "disk_usage=lambda p:SimpleNamespace(free=100000000000),poll_seconds=0.02)"
            )
            driver = subprocess.Popen([sys.executable, "-c", script],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                for _ in range(300):
                    if marker.exists():
                        break
                    if driver.poll() is not None:
                        out, err = driver.communicate()
                        self.fail(f"driver exited before traced run: {out}\n{err}")
                    time.sleep(0.02)
                self.assertTrue(marker.exists(), "fake simulator never started")
                driver.send_signal(signal.SIGTERM)
                _out, err = driver.communicate(timeout=10)
                self.assertNotEqual(driver.returncode, 0)
                self.assertIn("SIGTERM", err)
            finally:
                if driver.poll() is None:
                    driver.kill()
                    driver.wait(timeout=5)
            marker.unlink(missing_ok=True)
            self.assertFalse(list((root / "analysis" / "traces").rglob("ops.csv.gz")))
            self.assertFalse(list((root / "analysis" / "traces").rglob("trace.json")))
            self.assertFalse(list((root / "analysis").glob("nosig-e1-analysis-*")))
            self.assertFalse(list((root / "raw").rglob("*.jsonl")))

    def test_sigterm_during_trace_analysis_kills_child_and_cleans_staging(self):
        with tempfile.TemporaryDirectory(prefix="nosig-e1fix-analysis-sigterm-") as temp:
            root = Path(temp)
            analysis = root / "analysis"
            point = self.point()
            trace_dir = exp._trace_dir(analysis, point)
            trace_dir.mkdir(parents=True)
            (trace_dir / "trace.json").write_text(json.dumps({
                "seed": point.seed, "config_hash": "test-config", "sim_time_ns": 10,
                "ops_end_ns": 10, "lookahead_ns": 1, "num_lps": 2,
            }))
            marker = root / "analyzing"
            tools = root / "tools"
            tools.mkdir()
            analyzer = tools / "strict_bound"
            analyzer.write_text(
                "#!/usr/bin/env python3\n"
                "import pathlib,time\n"
                f"pathlib.Path({str(marker)!r}).write_text('running')\n"
                "time.sleep(120)\n",
                encoding="utf-8")
            analyzer.chmod(analyzer.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            script = (
                "import sys; from pathlib import Path; from types import SimpleNamespace; "
                f"sys.path.insert(0,{str(exp.ROOT / 'scripts')!r}); import exp; "
                f"exp.process_trace_products(Path({str(trace_dir)!r}),"
                f"exp.Point('E1','configs/S_direct.json','serial','serial','none','deferred',1,1,1,True),"
                f"Path({str(analysis)!r}),'source-sha',Path({str(tools)!r}),"
                "main_host='gpu4',host='gpu1',spec=exp.read_spec(),owned_trace=True,"
                "disk_usage=lambda p:SimpleNamespace(free=100000000000),poll_seconds=0.02)"
            )
            driver = subprocess.Popen([sys.executable, "-c", script],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                for _ in range(300):
                    if marker.exists():
                        break
                    if driver.poll() is not None:
                        out, err = driver.communicate()
                        self.fail(f"analysis driver exited before analyzer: {out}\n{err}")
                    time.sleep(0.02)
                self.assertTrue(marker.exists(), "fake analyzer never started")
                driver.send_signal(signal.SIGTERM)
                _out, err = driver.communicate(timeout=10)
                self.assertNotEqual(driver.returncode, 0)
                self.assertIn("SIGTERM", err)
            finally:
                if driver.poll() is None:
                    driver.kill()
                    driver.wait(timeout=5)
            marker.unlink(missing_ok=True)
            self.assertFalse(trace_dir.exists())
            self.assertFalse(list(analysis.glob("nosig-e1-analysis-*")))
            self.assertFalse(any(path.name.endswith(".tmp") for path in analysis.rglob("*")))

    def test_products_without_raw_row_recover_saved_result_without_rerunning(self):
        self.assertTrue(self.binary.is_file())
        point = self.point()
        with tempfile.TemporaryDirectory(prefix="nosig-e1fix-crash-gap-") as temp:
            root = Path(temp)
            raw, analysis = root / "raw", root / "analysis"
            with mock.patch.object(exp, "append_raw", side_effect=OSError("injected append crash")):
                with self.assertRaisesRegex(OSError, "injected append crash"):
                    exp.run_campaign(
                        [point], self.spec(), self.binary, raw, analysis, allow_dirty=True,
                        idle_checker=self.idle, process_sampler=self.sampler,
                        sim_time=0.002, disk_usage=self.disk_free,
                        non_main_host_allowed=True, main_host="gpu4",
                    )
            manifest = json.loads(exp.trace_manifest_path(analysis, point).read_text())
            self.assertFalse(manifest["raw_appended"])
            self.assertIsInstance(manifest["result_line"], dict)
            with mock.patch.object(exp, "_run_watched",
                                   side_effect=AssertionError("finished trace was rerun")):
                self.assertEqual(exp.run_campaign(
                    [point], self.spec(), self.binary, raw, analysis,
                    idle_checker=self.idle, process_sampler=self.sampler, sim_time=0.002,
                    disk_usage=self.disk_free,
                ), (0, 1))
            self.assertTrue(json.loads(exp.trace_manifest_path(analysis, point).read_text())
                            ["raw_appended"])
            rows = list((raw / "e1").glob("*.jsonl"))
            self.assertEqual(sum(len(path.read_text().splitlines()) for path in rows), 1)

    def test_prune_fails_if_trace_metadata_alone_exceeds_limit(self):
        with tempfile.TemporaryDirectory(prefix="nosig-e1fix-prune-size-") as temp:
            trace = Path(temp) / "trace"
            trace.mkdir()
            huge = trace / "trace.json"
            with huge.open("wb") as fh:
                fh.truncate(200_000_001)
            with self.assertRaisesRegex(RuntimeError, "pruning left"):
                exp._prune_trace_files(trace)

    def test_e1_integrity_reports_shortened_window_csv(self):
        with tempfile.TemporaryDirectory(prefix="nosig-e1fix-integrity-") as temp:
            csv_path = Path(temp) / "e1.csv"
            csv_path.write_text(
                "scenario,mode,rep,window,start_ns,window_events,largest_component_id,"
                "largest_component_lps,largest_component_events,partial\n"
                "C144,direct,1,0,0,1,0,1,1,0\n")
            result = exp._trace_integrity(
                self.point(), {"lookahead_ns": 10, "ops_end_ns": 25,
                               "sim_time_ns": 25}, csv_path, {"events": 1})
            self.assertFalse(result["trace_complete"])
            self.assertTrue(result["trace_warnings"])

    def test_existing_duplicate_trace_is_pruned_only_after_stream_identity_matches(self):
        with tempfile.TemporaryDirectory(prefix="nosig-e1fix-duplicate-") as temp:
            parent = Path(temp) / "traces"
            chosen, duplicate = parent / "t1-s1-r1-a", parent / "t1-s1-r2-b"
            for directory in (chosen, duplicate):
                directory.mkdir(parents=True)
                (directory / "trace.json").write_text(json.dumps({
                    "seed": 1, "config_hash": "same", "sim_time_ns": 10,
                    "ops_end_ns": 10, "lookahead_ns": 1,
                }))
                (directory / "ops.csv.gz").write_bytes(b"same operations")
                (directory / "window_bins.csv.gz").write_bytes(b"same windows")
                (directory / "trace-note.csv").write_text("small retained file")
            meta = json.loads((chosen / "trace.json").read_text())
            hashes = exp._hash_files((chosen / "ops.csv.gz", chosen / "window_bins.csv.gz"))
            removed = exp._prune_verified_duplicate_traces(
                parent, chosen, self.point(), meta, hashes)
            self.assertEqual(removed, 1)
            self.assertTrue((duplicate / "trace.json").is_file())
            self.assertTrue((duplicate / "trace-note.csv").is_file())
            self.assertFalse((duplicate / "ops.csv.gz").exists())

            (duplicate / "ops.csv.gz").write_bytes(b"different operations")
            self.assertEqual(exp._prune_verified_duplicate_traces(
                parent, chosen, self.point(), meta, hashes), 0)
            self.assertTrue((duplicate / "ops.csv.gz").exists())

    def test_traced_result_is_not_appended_twice_across_host_files(self):
        point = self.point()
        with tempfile.TemporaryDirectory(prefix="nosig-e1fix-raw-resume-") as temp:
            root = Path(temp) / "raw" / "e1"
            main = root / "gpu4.jsonl"
            worker = root / "gpu1.jsonl"
            main.parent.mkdir(parents=True)
            prior = {"git_hash": "same-build", "git_dirty": False,
                     "build_type": "Release", "config_hash": "canonical",
                     "threads": 1, "seed": 1,
                     "extra": {"config_source_sha256": "same-source",
                               "variant": point.variant, "rep": 1}}
            main.write_text(json.dumps(prior) + "\n")
            row = dict(prior)
            row["extra"] = dict(prior["extra"])
            self.assertFalse(exp.append_raw(worker, row, point, "same-build",
                                            "same-source", allow_dirty=False))
            self.assertEqual(worker.read_text(), "")

    def test_timing_campaign_rejects_non_main_host(self):
        with mock.patch.object(exp.socket, "gethostname", return_value="gpu1.example"):
            with self.assertRaises(SystemExit) as raised:
                exp.main(["--experiment", "E3", "--main-host", "gpu4", "--foreground"])
        self.assertEqual(raised.exception.code, 2)
        with self.assertRaisesRegex(ValueError, "only valid for traced E1/E2"):
            exp.validate_host_permission([self.point("E3", trace=False)],
                                         "gpu1", "gpu4", True)


if __name__ == "__main__":
    unittest.main()
