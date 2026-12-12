#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import ast
import csv
import contextlib
import json
import io
import math
import os
import re
import statistics
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ANALYSIS = ROOT / "analysis"
sys.path.insert(0, str(ANALYSIS))
from make_synthetic import generate  # noqa: E402

REQUIRED_MACROS = (
    "cpuModel", "numCores", "maxThreads", "compilerFlags", "numSatL", "numGsL",
    "speedupL", "speedupM", "speedupCentralL", "gainOverCentralL", "effMaxL",
    "strictBoundM", "strictBoundL", "mergedShareM", "imbalanceStaticM", "naiveBias",
    "eventsPerWindowM", "serialEventRate", "traceInputsComplete",
)
EXTRA_MACROS = (
    "sequenceRingSpeedup", "sequenceMaxProcs", "sequenceRingEvents", "sequenceRingEventRate",
    "centralSaturationThreads", "centralManagerWaitPct", "staticBarrierWaitPct",
    "orderfreeLockWaitPct", "eventsPerWindowHalfEffThreshold", "naiveBiasCI", "naiveBiasN",
    "naiveBiasRace", "naiveBiasRaceCI", "deferredBiasM", "deferredBiasMCI",
    "deferredBiasRace", "deferredBiasRaceCI", "naiveOffsetM", "naiveOffsetMCI",
    "speedupLMin", "speedupLMax", "speedupMMin", "speedupMMax",
    "speedupCentralLMin", "speedupCentralLMax", "gainOverCentralLMin",
    "gainOverCentralLMax",
    "miciusRateHz", "miciusPairs", "miciusQberPct", "miciusSimTime",
    "miciusExtraLossDb", "miciusTzero", "miciusMinElevDeg",
    "eventsPerWindowSdirect", "eventsPerWindowSmemory", "eventsPerWindowMdirect",
    "eventsPerWindowMmemory", "eventsPerWindowLdirect", "eventsPerWindowLmemory",
    *(name + suffix for name in (
        "speedupLMem", "speedupMMem", "speedupCentralLMem", "speedupOneThreadM",
        "speedupOneThreadMMem", "weakEffDirect", "weakEffMemory",
        "eventsPerWindowHalfEffSpeedup",
    ) for suffix in ("", "Min", "Max")),
)


FONT_SIZE_KEYWORDS = {"fontsize", "font_size", "size", "title_fontsize", "labelsize"}


def assert_font_sizes_are_static_and_large(test: unittest.TestCase, tree: ast.AST,
                                            filename: str) -> None:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            test.assertNotEqual(keyword.arg, "title",
                                f"in-figure title at {filename}:{node.lineno}")
            if keyword.arg not in FONT_SIZE_KEYWORDS:
                continue
            test.assertIsInstance(keyword.value, ast.Constant,
                                  f"variable font size at {filename}:{node.lineno}")
            test.assertIsInstance(keyword.value.value, (int, float),
                                  f"non-numeric font size at {filename}:{node.lineno}")
            test.assertGreaterEqual(float(keyword.value.value), 8.0,
                                    f"{filename}:{node.lineno}")
        if getattr(node.func, "attr", "") in {"set_fontsize", "set_size"}:
            test.assertTrue(node.args, f"missing font size at {filename}:{node.lineno}")
            test.assertIsInstance(node.args[0], ast.Constant,
                                  f"variable font size at {filename}:{node.lineno}")
            test.assertGreaterEqual(float(node.args[0].value), 8.0,
                                    f"{filename}:{node.lineno}")
        test.assertNotIn(getattr(node.func, "attr", ""), {"set_title", "suptitle", "title"},
                         f"in-figure title at {filename}:{node.lineno}")
def run_figures(results: Path, out: Path, *, allow_partial: bool = False) -> subprocess.CompletedProcess:
    command = ["uv", "run", "python", "scripts/run_target.py", "figures",
               "--results", str(results), "--out", str(out)]
    if allow_partial:
        command.append("--allow-partial")
    return subprocess.run(
        command,
        cwd=ROOT, capture_output=True, text=True, timeout=300,
    )


def load_driver():
    path = ROOT / "scripts" / "exp.py"
    spec = importlib.util.spec_from_file_location("nosig_exp_driver", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows),
                    encoding="utf-8")


def compile_table(path: Path, environment: str) -> str:
    with tempfile.TemporaryDirectory(prefix="nosig-tex-table-") as temp:
        work = Path(temp)
        (work / path.name).write_bytes(path.read_bytes())
        document = "\n".join((
            r"\documentclass[sigplan,10pt]{acmart}",
            r"\newcommand{\PH}[1]{#1}",
            r"\hfuzz=0pt",
            r"\begin{document}",
            r"\twocolumn",
            rf"\begin{{{environment}}}",
            r"\centering",
            r"\typeout{NOSIG table line width: \the\linewidth}",
            rf"\input{{{path.name}}}",
            rf"\end{{{environment}}}",
            r"\clearpage",
            r"\end{document}",
        ))
        (work / "check.tex").write_text(document, encoding="utf-8")
        texinputs = os.pathsep.join((str(ROOT / "docs" / "template"),
                                     os.environ.get("TEXINPUTS", ""), ""))
        proc = subprocess.run(
            ["pdflatex", "-halt-on-error", "-interaction=nonstopmode", "check.tex"],
            cwd=work, env={**os.environ, "TEXINPUTS": texinputs},
            capture_output=True, text=True, timeout=60,
        )
        if proc.returncode:
            raise AssertionError(f"{path.name} failed to compile:\n{proc.stdout}\n{proc.stderr}")
        return (work / "check.log").read_text(encoding="utf-8", errors="replace")


def macro_number(text: str, name: str) -> float:
    match = re.search(r"\\newcommand\{\\" + re.escape(name) + r"\}\{([-+0-9.eE]+)\}", text)
    if not match:
        raise AssertionError(f"macro {name} missing numeric value")
    return float(match.group(1))


def independent_speedups(rows: list[dict], config: str, store: str,
                         threads: int) -> dict[int, float]:
    serial = [row for row in rows if row.get("engine") == "serial"
              and row.get("config_name") == config]
    serial_mean = statistics.mean(float(row["wall_s"]) for row in serial)
    values = {}
    for row in rows:
        if (row.get("engine") != "parallel" or row.get("store") != store
                or row.get("sched") != "dynamic" or row.get("threads") != threads
                or row.get("config_name") != config):
            continue
        ex = row.get("extra", {})
        values[int(ex["rep"])] = serial_mean / float(row["wall_s"])
    return values


def run_numbers(results: Path, out: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["uv", "run", "python", "analysis/write_numbers.py",
         "--results", str(results), "--out", str(out)],
        cwd=ROOT, capture_output=True, text=True, timeout=180,
    )


class AnalysisOutputsTest(unittest.TestCase):
    def test_generated_configs_match_committed_files(self):
        committed = ROOT / "configs" / "generated"
        w_files = list(committed.glob("W*_*.json"))
        self.assertTrue(w_files)
        core_count = max(int(path.stem[1:path.stem.index("_")]) for path in w_files)
        with tempfile.TemporaryDirectory(prefix="nosig-generated-configs-") as temp:
            regenerated = Path(temp) / "generated"
            proc = subprocess.run(
                [sys.executable, "scripts/gen_configs.py", "--out-dir", str(regenerated),
                 "--physical-cores", str(core_count)],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            expected_names = {path.name for path in committed.glob("*.json")}
            actual_names = {path.name for path in regenerated.glob("*.json")}
            self.assertEqual(actual_names, expected_names)
            for name in sorted(expected_names):
                self.assertEqual((regenerated / name).read_bytes(), (committed / name).read_bytes(),
                                 f"stale generated config: {name}")

    def test_generated_tex_math_and_table_widths(self):
        with tempfile.TemporaryDirectory(prefix="nosig-tex-math-") as temp:
            synth = Path(temp) / "synthetic"
            out = Path(temp) / "figures"
            generate(synth)
            proc = run_figures(synth, out)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            for path in out.glob("*.tex"):
                content = path.read_text(encoding="utf-8")
                text_mode = re.sub(r"(?<!\\)\$(?:\\.|[^$])*?(?<!\\)\$", "", content,
                                   flags=re.DOTALL)
                self.assertNotIn(r"\mathrm", text_mode, path.name)
            for name, environment in (("tab_e8_correct.tex", "table"),
                                      ("tab_e6_ablation.tex", "table*"),
                                      ("tab_timing.tex", "table*")):
                with self.subTest(table=name):
                    log = compile_table(out / name, environment)
                    width_pt = float(re.search(r"NOSIG table line width: ([0-9.]+)pt", log)[1])
                    self.assertAlmostEqual(width_pt / 72.27,
                                           3.33 if environment == "table" else 7.0, delta=0.02)
                    overfull = [line for line in log.splitlines() if r"Overfull \hbox" in line]
                    self.assertEqual(overfull, [], name)

    def test_scale_axis_limits_cover_padded_measurements(self):
        from fig_e3_e4_scale import _padded_log_limits

        measured = [0.084, 0.52, 2.54, 14.24]
        lower, upper = _padded_log_limits(measured)
        self.assertLess(lower, min(measured))
        self.assertGreater(upper, max(measured))
        self.assertAlmostEqual(lower * 1.12, min(measured))
        self.assertAlmostEqual(upper / 1.12, max(measured))
        self.assertIsNone(_padded_log_limits([]))

    def test_rebuttal_partial_rows_invariance_and_outputs(self):
        from rebuttal import generate

        with tempfile.TemporaryDirectory(prefix="nosig-rebuttal-") as temp:
            temp_root = Path(temp)
            results = temp_root / "results"
            hosts = dict(E10="ws2", E11="ws2", E12="ws3", E13="ws3", E14="ws2", E15="ws2")
            campaign = temp_root / "campaign.json"
            campaign.write_text(json.dumps({
                "schema": 1,
                "experiments": {
                    name: {"directory": name.lower(), "hostname": host,
                           "git_hashes": ["342b4cf"]}
                    for name, host in hosts.items()
                },
            }), encoding="utf-8")
            counts = {"arrivals": 20, "events_by_type": {"emit": 10}}

            def add(experiment, config, walls, *, threads=1, sched="none", host=None):
                host = host or hosts[experiment]
                path = results / "raw" / experiment.lower() / f"{host}.jsonl"
                path.parent.mkdir(parents=True, exist_ok=True)
                serial = sched == "none"
                with path.open("a", encoding="utf-8") as sink:
                    for rep, wall in enumerate(walls, 1):
                        row_counts = dict(counts, naive_reads=rep if serial else 100 + rep)
                        mismatch = config == "S_memory" and threads == 2 and rep == 5
                        if mismatch:
                            row_counts["arrivals"] = 21
                        row = {
                            "timestamp": f"2026-12-08T06:{experiment[1:]}:{rep:02d}Z",
                            "hostname": host, "git_hash": "342b4cf123456789",
                            "config_hash": f"synthetic-{config}", "config_name": config,
                            "mode": "memory" if "memory" in config else "direct",
                            "engine": "serial" if serial else "parallel",
                            "store": "serial" if serial else "orderfree",
                            "sched": sched, "obs": "deferred", "threads": threads,
                            "seed": 1, "sim_time_s": 15.0 if "_15s" in config else 60.0,
                            "events": 101 if mismatch else 100, "wall_s": wall,
                            "windows": 0 if serial else 10, "metrics": {"counts": row_counts},
                            "extra": {"experiment": experiment, "rep": rep,
                                      "cpu_model": "Synthetic CPU", "physical_cores": 16},
                        }
                        sink.write(json.dumps(row) + "\n")

            add("E10", "S_memory", [10.0, 10.1, 9.9, 10.2, 9.8])
            add("E10", "S_memory", [5.0, 5.1, 4.9, 5.2, 4.8], sched="dynamic")
            add("E10", "S_memory", [1, 1, 1, 1, 10], threads=2, sched="dynamic")
            add("E10", "M_memory", [20] * 5)
            add("E10", "M_memory", [4, 4, 4, 4, 40], sched="dynamic")
            add("E10", "L_memory_15s", [30] * 5)
            add("E10", "L_memory_15s", [5] * 5, threads=16, sched="dynamic")
            add("E15", "M_memory", [24, 24, 25, 26, 60])
            add("E15", "L_memory_15s", [32] * 5)
            add("E11", "M_memory", [10, 11, 12, 13, 49])
            add("E11", "M_memory", [4, 2, 6, 3, 5], threads=16, sched="static-geo")
            add("E11", "M_memory", [500], host="ws3")
            add("E12", "M_direct_R5p9MHz", [10, 10, 10, 11.5, 12])
            add("E12", "M_direct_R5p9MHz", [5, 6, 7, 8, 29], threads=4, sched="dynamic")
            for suffix, wall in (("", 10), ("_slack00", 9), ("_slack01", 11),
                                 ("_slack05", 12), ("_slack10", 10), ("_period0", 12),
                                 ("_period4", 11), ("_period40", 9)):
                add("E13", f"M_direct{suffix}", [wall] * 4 + [100],
                    threads=16, sched="dynamic")
            add("E14", "L_memory", [100, 110, 200])
            add("E14", "L_memory", [20, 22, 80], threads=16, sched="dynamic")

            out = temp_root / "figures"
            problems = generate(results, out, campaign_path=campaign, root=ROOT)
            report = (out / "REBUTTAL_NUMBERS.md").read_text(encoding="utf-8")
            self.assertIn("median Serial wall time divided by the median NoSig wall time", report)
            self.assertIn("C528 | E10 + E15 (used) | 22.000 / 25.900 (10/10)", report)
            self.assertIn("C528 / 1 | 4.000 / 11.200 (5/5) | 5.0 | 6.2 | 5.5", report)
            self.assertIn("ignored ws3/M_memory", report)
            self.assertIn("0/5 paired repetitions", report)
            self.assertEqual(sum("count mismatch" in problem for problem in problems), 1)
            self.assertTrue(any("dispersion >10%" in problem for problem in problems))
            self.assertTrue((out / "fig_rebuttal_memory_scaling.pdf").read_bytes().startswith(b"%PDF-"))
            macros = (out / "numbers_rebuttal.tex").read_text(encoding="utf-8")
            definitions = re.findall(r"\\newcommand\{\\([^}]+)\}\{(.*)\}", macros)
            self.assertEqual(len(dict(definitions)), len(definitions))
            self.assertTrue(all(re.fullmatch(r"[A-Za-z]+", name) for name, _ in definitions))
            self.assertNotIn("Reb", macros)
            expected = {
                "memSpeedupSOne": "2.0", "memSpeedupSTwo": "10.0", "memSpeedupMOne": "5.5",
                "memSpeedupLSixteen": "6.2", "memEffLSixteen": "38.8",
                "memSchedGeo": "3.0", "memSchedGeoMin": "2.0", "memSchedGeoMax": "9.8",
                "memSchedSA": r"\textbf{TBD}", "lowRateDirectFour": "1.4",
                "stickySlackSpreadM": "30.0", "stickyPeriodZeroSlowdownM": "20.0",
                "stickyPeriodFourSlowdownM": "10.0", "stickyPeriodFortyChangeM": "-10.0",
                "longMemorySpeedupFifteen": "6.2", "longMemorySpeedupSixty": "5.0",
                "rebCpu": "Synthetic CPU", "rebCores": "16", "rebSerialRuns": "10",
            }
            for name, value in expected.items():
                self.assertEqual(dict(definitions).get(name), value, name)
            self.assertIn(r"| `\memSpeedupSOne` | `2.0` | Serial 5/5, NoSig 5/5 |", report)
            outliers = report.split("## Interference outliers")[1].split("## ")[0]
            for timestamp in ("06:11:05Z", "06:12:05Z", "06:14:03Z", "06:15:04Z", "06:15:05Z"):
                self.assertIn(f"2026-12-08T{timestamp}", outliers)
            self.assertNotIn("2026-12-08T06:12:04Z", outliers)  # Exactly 15% above median.
            self.assertEqual(outliers.count("2026-12-08T"), 5)

    def test_breakdown_variant_labels_are_compact_and_unique(self):
        from fig_e5_breakdown import (SCHEDULERS, STORES, _bar_label)

        variants = [("serial", "none")] + [
            (store, sched) for store in STORES for sched in SCHEDULERS]
        labels = [_bar_label(variant) for variant in variants]
        self.assertEqual(len(labels), 21)
        self.assertEqual(labels[0], "SER")
        self.assertEqual(len(labels), len(set(labels)))
        self.assertLessEqual(max(map(len, labels)), 6)
        self.assertEqual(labels[1], "OF/GEO")
        self.assertEqual(labels[-1], "GL/CLM")

    def test_figure_text_policy_is_at_least_eight_points(self):
        import matplotlib.pyplot as plt
        from _common import DataHygieneError, setup_style, validate_figure

        setup_style()
        for key in ("font.size", "axes.labelsize", "axes.titlesize",
                    "legend.fontsize", "xtick.labelsize", "ytick.labelsize"):
            self.assertGreaterEqual(float(plt.rcParams[key]), 8.0, key)
        for path in ANALYSIS.glob("*.py"):
            if path.name == "test_analysis.py":
                continue  # This module contains intentionally undersized negative fixtures.
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            assert_font_sizes_are_static_and_large(self, tree, path.name)

        bad_variable = ast.parse("ax.text(0, 0, 'x', fontsize=font_size)")
        with self.assertRaises(AssertionError):
            assert_font_sizes_are_static_and_large(self, bad_variable, "bad-variable.py")
        bad_title_size = ast.parse("ax.text(0, 0, 'x', title_fontsize=7)")
        with self.assertRaises(AssertionError):
            assert_font_sizes_are_static_and_large(self, bad_title_size, "bad-size.py")
        bad_size = ast.parse("ax.text(0, 0, 'x', size=7)")
        with self.assertRaises(AssertionError):
            assert_font_sizes_are_static_and_large(self, bad_size, "bad-size-keyword.py")
        variable_size = ast.parse("ax.text(0, 0, 'x', size=font_size)")
        with self.assertRaises(AssertionError):
            assert_font_sizes_are_static_and_large(self, variable_size, "variable-size.py")
        variable_title_size = ast.parse("ax.legend(title_fontsize=legend_size)")
        with self.assertRaises(AssertionError):
            assert_font_sizes_are_static_and_large(self, variable_title_size,
                                                   "variable-title-size.py")
        titled = ast.parse("ax.set_title('not allowed')")
        with self.assertRaises(AssertionError):
            assert_font_sizes_are_static_and_large(self, titled, "title.py")
        property_titled = ast.parse("ax.set(title='not allowed')")
        with self.assertRaises(AssertionError):
            assert_font_sizes_are_static_and_large(self, property_titled, "title-keyword.py")

        good = plt.figure(figsize=(7.0, 2.0))
        good.text(0.1, 0.1, "8 pt", fontsize=8)
        validate_figure(good)
        plt.close(good)
        single_column = plt.figure(figsize=(3.33, 2.0))
        validate_figure(single_column)
        plt.close(single_column)
        too_narrow = plt.figure(figsize=(5.0, 2.0))
        with self.assertRaises(DataHygieneError):
            validate_figure(too_narrow)
        plt.close(too_narrow)
        too_small = plt.figure(figsize=(3.33, 2.0))
        too_small.text(0.1, 0.1, "7 pt", fontsize=7)
        with self.assertRaises(DataHygieneError):
            validate_figure(too_small)
        plt.close(too_small)

    def test_synthetic_pipeline_and_no_data(self):
        with tempfile.TemporaryDirectory(prefix="nosig-p78-analysis-") as temp:
            temp_root = Path(temp)
            synth = temp_root / "synthetic"
            out = temp_root / "figures"
            generate(synth)
            for experiment in ("e1", "e2", "e3", "e4", "e5", "e7", "e8", "e9"):
                self.assertTrue(list((synth / "raw" / experiment).glob("*.jsonl")), experiment)
            for scenario in ("C144", "C528", "C1584"):
                for mode in ("direct", "memory"):
                    self.assertTrue((synth / "analysis" / f"E1_{scenario}_{mode}.csv").is_file())
            self.assertFalse((synth / "analysis" / "E2_M_long.csv").exists())
            self.assertTrue((synth / "analysis" / "E2_M_long_heatmap.csv.gz").is_file())
            self.assertTrue((synth / "analysis" / "E2_imbalance.csv").is_file())
            proc = run_figures(synth, out)
            if proc.returncode:
                raise AssertionError("synthetic figures failed:\n" +
                                     "\n".join((proc.stdout + proc.stderr).splitlines()[-80:]))
            expected = (
                "fig_e1_e2_why.pdf", "fig_e3_e4_scale.pdf", "fig_e5_breakdown.pdf",
                "fig_e9_bias.pdf", "tab_e6_ablation.tex", "tab_e8_correct.tex",
                "tab_workloads_fill.tex", "tab_timing.tex", "timing_cohorts.csv", "numbers.tex", "REPORT.md",
            )
            for filename in expected:
                self.assertTrue((out / filename).is_file(), filename)
            for filename in (name for name in expected if name.endswith(".pdf")):
                content = (out / filename).read_bytes()
                self.assertGreater(len(content), 500, filename)
                self.assertTrue(content.startswith(b"%PDF-"), filename)
                self.assertIn(b"%%EOF", content[-1024:], filename)
            report = (out / "REPORT.md").read_text(encoding="utf-8")
            self.assertIn("C528 strong-scaling headline", report)
            self.assertIn("Ratio of means and median cross-check", report)
            self.assertIn("E9 race effect and read-time offset", report)
            self.assertIn("Timing dispersion", report)
            from p8_report import verify_pdfs
            verify_pdfs(out)
            numbers = (out / "numbers.tex").read_text(encoding="utf-8")
            definitions = re.findall(r"\\newcommand\{\\([^}]+)\}", numbers)
            self.assertTrue(all(re.fullmatch(r"[A-Za-z]+", name) for name in definitions))
            self.assertCountEqual(definitions, REQUIRED_MACROS + EXTRA_MACROS)
            for macro in REQUIRED_MACROS + EXTRA_MACROS:
                count = len(re.findall(r"\\newcommand\{\\" + re.escape(macro) + r"\}", numbers))
                self.assertEqual(count, 1, macro)
            self.assertRegex(numbers, r"\\newcommand\{\\speedupL\}\{10\.0\}")
            self.assertIn(r"% Direct mode: \speedupL, \speedupM, \effMaxL, and \gainOverCentralL.", numbers)
            for name, expected_value in (
                ("miciusRateHz", "0.34"), ("miciusPairs", "137"), ("miciusQberPct", "2.5"),
                ("miciusSimTime", "400"), ("miciusExtraLossDb", "4.64"),
                ("miciusTzero", "0.43"), ("miciusMinElevDeg", "16.7"),
            ):
                self.assertIn(rf"\newcommand{{\{name}}}{{{expected_value}}}", numbers)
            table_e6 = (out / "tab_e6_ablation.tex").read_text(encoding="utf-8")
            self.assertIn("15 s selected", table_e6)
            self.assertIn("5/5 repetitions observed", table_e6)
            self.assertIn("Central 1", table_e6)
            self.assertIn("Sharded 4", table_e6)
            e8_table = (out / "tab_e8_correct.tex").read_text(encoding="utf-8")
            self.assertEqual(e8_table.count("Seeds matching all counts} & 20/20"), 2)
            self.assertNotIn(r"\PH{yes}", e8_table)
            self.assertIn(r"$\Delta$ at", e8_table)
            self.assertIn("Key (Mbit)", e8_table)

            e3_rows = read_jsonl(next((synth / "raw" / "e3").glob("*.jsonl")))
            with (out / "timing_cohorts.csv").open() as handle:
                timing_rows = list(csv.DictReader(handle))
            for sweep, raw in (("E3", e3_rows),
                               ("E5", read_jsonl(next((synth / "raw" / "e5").glob("*.jsonl"))))):
                point = [r for r in timing_rows if r["sweep"] == sweep and
                         r["config_name"] == "L_direct" and r["store"] == "orderfree"
                         and r["sched"] == "dynamic" and int(r["cores"]) == int(raw[0]["extra"]["physical_cores"])]
                self.assertEqual(len(point), 5)
                base = statistics.mean(r["wall_s"] for r in raw if
                                       r["config_name"] == "L_direct" and r["engine"] == "serial")
                for row in point:
                    self.assertAlmostEqual(float(row["serial_mean_s"]), base)
                    self.assertAlmostEqual(float(row["speedup"]), base / float(row["wall_s"]))
            max_threads = max(int(row["extra"]["physical_cores"]) for row in e3_rows)
            speed_l = independent_speedups(e3_rows, "L_direct", "orderfree", max_threads)
            speed_m = independent_speedups(e3_rows, "M_direct", "orderfree", max_threads)
            central_l = independent_speedups(e3_rows, "L_direct", "central", max_threads - 1)
            expected_speed_l = statistics.mean(speed_l.values())
            expected_speed_m = statistics.mean(speed_m.values())
            expected_gain = statistics.mean(speed_l[rep] / central_l[rep] for rep in speed_l)
            self.assertAlmostEqual(macro_number(numbers, "speedupL"), expected_speed_l, places=1)
            self.assertAlmostEqual(macro_number(numbers, "speedupM"), expected_speed_m, places=1)
            self.assertAlmostEqual(macro_number(numbers, "speedupLMin"), min(speed_l.values()),
                                   places=1)
            self.assertAlmostEqual(macro_number(numbers, "speedupLMax"), max(speed_l.values()),
                                   places=1)
            self.assertAlmostEqual(macro_number(numbers, "speedupMMin"), min(speed_m.values()),
                                   places=1)
            self.assertAlmostEqual(macro_number(numbers, "speedupMMax"), max(speed_m.values()),
                                   places=1)
            self.assertAlmostEqual(macro_number(numbers, "speedupCentralLMin"),
                                   min(central_l.values()), places=1)
            self.assertAlmostEqual(macro_number(numbers, "speedupCentralLMax"),
                                   max(central_l.values()), places=1)
            self.assertAlmostEqual(macro_number(numbers, "gainOverCentralL"), expected_gain, places=1)
            self.assertAlmostEqual(macro_number(numbers, "effMaxL"),
                                   expected_speed_l / max_threads, places=1)
            for name, config, store, workers in (
                ("speedupLMem", "L_memory", "orderfree", max_threads),
                ("speedupMMem", "M_memory", "orderfree", max_threads),
                ("speedupCentralLMem", "L_memory", "central", max_threads - 1),
                ("speedupOneThreadM", "M_direct", "orderfree", 1),
                ("speedupOneThreadMMem", "M_memory", "orderfree", 1),
            ):
                reps = independent_speedups(e3_rows, config, store, workers).values()
                for suffix, aggregate in (("", statistics.mean), ("Min", min), ("Max", max)):
                    expected_value = float(f"{aggregate(reps):.1f}")
                    self.assertEqual(macro_number(numbers, name + suffix), expected_value)

            from fig_e3_e4_scale import _weak_mean, _weak_pair_key, weak_efficiency
            e4_rows = read_jsonl(next((synth / "raw" / "e4").glob("*.jsonl")))
            weak, weak_issues = weak_efficiency(e4_rows)
            self.assertFalse(weak_issues)
            w16_direct = weak[("direct", 16)]
            self.assertEqual(len(w16_direct), 5)
            self.assertAlmostEqual(_weak_mean([(1, 1.0), (2, 2.0), (3, 9.0)]), 4.0)
            target = next(row for row in e4_rows if row.get("config_name") == "W16_direct"
                          and int(row["extra"]["rep"]) == 1)
            base = next(row for row in e4_rows if row.get("config_name") == "W1_direct"
                        and _weak_pair_key(row) == _weak_pair_key(target))
            expected_ratio = float(base["wall_s"]) / float(target["wall_s"])
            self.assertAlmostEqual(dict(w16_direct)[1], expected_ratio)
            for mode in ("direct", "memory"):
                reps = [value for _, value in weak[(mode, max_threads)]]
                for suffix, aggregate in (("", statistics.mean), ("Min", min), ("Max", max)):
                    self.assertEqual(macro_number(numbers, f"weakEff{mode.title()}{suffix}"),
                                     float(f"{aggregate(reps):.2f}"))

            e7_rows = read_jsonl(next((synth / "raw" / "e7").glob("*.jsonl")))
            threshold = macro_number(numbers, "eventsPerWindowHalfEffThreshold")
            threshold_row = next(row for row in e7_rows if row["engine"] == "serial"
                                 and abs(row["metrics"]["derived"]["events_per_window"]
                                         - threshold) < 0.05)
            reps = independent_speedups(e7_rows, threshold_row["config_name"],
                                        "orderfree", max_threads).values()
            for suffix, aggregate in (("", statistics.mean), ("Min", min), ("Max", max)):
                self.assertEqual(macro_number(numbers, "eventsPerWindowHalfEffSpeedup" + suffix),
                                 float(f"{aggregate(reps):.1f}"))

            with (synth / "analysis" / "E1_C528_memory.csv").open() as e1_fh:
                e1_rows = list(csv.DictReader(e1_fh))
            e1_by_rep = {}
            for rep in sorted({int(row["rep"]) for row in e1_rows}):
                values = [row for row in e1_rows if int(row["rep"]) == rep]
                total = sum(int(row["window_events"]) for row in values)
                numerator = sum(int(row["window_events"]) ** 2
                                / int(row["largest_component_events"])
                                for row in values if int(row["window_events"]) > 0)
                e1_by_rep[rep] = numerator / total
            self.assertAlmostEqual(macro_number(numbers, "strictBoundM"),
                                   statistics.median(e1_by_rep.values()), places=2)

            e9_rows = read_jsonl(next((synth / "raw" / "e9").glob("*.jsonl")))
            for row in e9_rows:
                row["_experiment"] = "E9"
            from _common import e9_bias_statistics
            e9_stats = e9_bias_statistics(e9_rows, max_threads)
            naive_m50 = [row for row in e9_rows
                         if row.get("config_name") == "E9_M_memory_tau50"
                         and row.get("obs") == "naive"]
            serial_offsets = [row["metrics"]["outcomes"]["fidelity_naive_mean"]
                              - row["metrics"]["outcomes"]["fidelity_deferred_mean"]
                              for row in naive_m50 if row.get("engine") == "serial"]
            parallel_offsets = [row["metrics"]["outcomes"]["fidelity_naive_mean"]
                                 - row["metrics"]["outcomes"]["fidelity_deferred_mean"]
                                 for row in naive_m50 if row.get("engine") == "parallel"
                                 and row.get("threads") == max_threads]
            self.assertAlmostEqual(e9_stats[("M_memory", 50, "offset_serial")]["mean"],
                                   statistics.mean(serial_offsets))
            self.assertAlmostEqual(e9_stats[("M_memory", 50, "offset_parallel")]["mean"],
                                   statistics.mean(parallel_offsets))
            e9_serial = {}
            for row in e9_rows:
                ex = row.get("extra", {})
                if (row.get("engine") == "serial" and row.get("obs") == "naive"
                        and row.get("config_name") == "E9_M_memory_tau50"):
                    e9_serial[(row["hostname"], row["git_hash"], row["compiler_flags"],
                               row["config_hash"], row["seed"], ex.get("rep"), row["mode"],
                               row["obs"])] = row
            bias_samples = []
            for row in e9_rows:
                ex = row.get("extra", {})
                if (row.get("engine") != "parallel" or row.get("obs") != "naive"
                        or row.get("config_name") != "E9_M_memory_tau50"
                        or row.get("threads") != max_threads):
                    continue
                key = (row["hostname"], row["git_hash"], row["compiler_flags"],
                       row["config_hash"], row["seed"], ex.get("rep"), row["mode"], row["obs"])
                bias_samples.append(float(row["metrics"]["outcomes"]["fidelity_naive_mean"])
                                     - float(e9_serial[key]["metrics"]["outcomes"]
                                              ["fidelity_naive_mean"]))
            bias_mean = statistics.mean(bias_samples)
            from scipy.stats import t as student_t
            bias_half = (student_t.ppf(0.975, len(bias_samples) - 1)
                         * statistics.stdev(bias_samples) / math.sqrt(len(bias_samples)))
            self.assertAlmostEqual(macro_number(numbers, "naiveBias"), bias_mean, places=4)
            self.assertAlmostEqual(macro_number(numbers, "naiveBiasCI"), bias_half, places=4)
            self.assertEqual(macro_number(numbers, "naiveBiasN"), 20)
            self.assertAlmostEqual(macro_number(numbers, "naiveBiasRace"),
                                   e9_stats[("micro_race", 50, "race_naive")]["mean"], places=4)
            self.assertAlmostEqual(macro_number(numbers, "naiveBiasRaceCI"),
                                   e9_stats[("micro_race", 50, "race_naive")]["ci"], places=4)
            self.assertAlmostEqual(macro_number(numbers, "deferredBiasM"),
                                   e9_stats[("M_memory", 50, "race_deferred")]["mean"], places=4)
            self.assertAlmostEqual(macro_number(numbers, "deferredBiasMCI"),
                                   e9_stats[("M_memory", 50, "race_deferred")]["ci"], places=4)
            self.assertAlmostEqual(macro_number(numbers, "deferredBiasRace"),
                                   e9_stats[("micro_race", 50, "race_deferred")]["mean"], places=4)
            self.assertAlmostEqual(macro_number(numbers, "deferredBiasRaceCI"),
                                   e9_stats[("micro_race", 50, "race_deferred")]["ci"], places=4)
            self.assertAlmostEqual(macro_number(numbers, "naiveOffsetM"),
                                   e9_stats[("M_memory", 50, "offset_parallel")]["mean"], places=4)
            self.assertAlmostEqual(macro_number(numbers, "naiveOffsetMCI"),
                                   e9_stats[("M_memory", 50, "offset_parallel")]["ci"], places=4)

            e1_rows = read_jsonl(next((synth / "raw" / "e1").glob("*.jsonl")))
            for row in e1_rows:
                size, mode = row["config_name"].split("_")
                windows = row["metrics"]["derived"]["events_per_window"]
                integer_tex = f"{windows:,.0f}".replace(",", "{,}")
                self.assertIn(rf"\newcommand{{\eventsPerWindow{size}{mode}}}{{{integer_tex}}}",
                              numbers)
            m_serial = [row for row in e1_rows if row.get("engine") == "serial"
                        and row.get("config_name") == "M_direct"]
            expected_events_window = statistics.median(
                float(row["metrics"]["derived"]["events_per_window"]) for row in m_serial)
            self.assertAlmostEqual(macro_number(numbers, "eventsPerWindowM"),
                                   expected_events_window, places=1)

            with (synth / "analysis" / "E2_imbalance.csv").open() as e2_fh:
                e2_rows = list(csv.DictReader(e2_fh))
            max_e2_threads = max(int(row["thread_count"]) for row in e2_rows)
            e2_by_rep = {}
            for rep in sorted({int(row["rep"]) for row in e2_rows}):
                ratios = [float(row["max_mean"]) for row in e2_rows
                          if int(row["rep"]) == rep
                          and int(row["thread_count"]) == max_e2_threads
                          and row["placement"] == "static-oracle"
                          and int(row["events"]) > 0]
                e2_by_rep[rep] = statistics.median(ratios)
            self.assertAlmostEqual(macro_number(numbers, "imbalanceStaticM"),
                                   statistics.median(e2_by_rep.values()), places=2)

            from tab_e8_correct import counts_identical
            e8_rows = read_jsonl(next((synth / "raw" / "e8").glob("*.jsonl")))
            direct_e8 = [row for row in e8_rows if row.get("mode") == "direct"]
            self.assertEqual(counts_identical(direct_e8, "parallelmax", "direct", max_threads),
                             "yes")
            missing_optional_count = [dict(row) for row in direct_e8]
            for row in missing_optional_count:
                if (row.get("engine") == "parallel" and row.get("threads") == max_threads):
                    row["metrics"] = dict(row["metrics"])
                    row["metrics"]["counts"] = dict(row["metrics"]["counts"])
                    row["metrics"]["counts"].pop("naive_reads", None)
            self.assertEqual(counts_identical(missing_optional_count, "parallelmax", "direct",
                                              max_threads), "yes")
            changed_shared_count = [dict(row) for row in direct_e8]
            for row in changed_shared_count:
                if (row.get("engine") == "parallel" and row.get("threads") == max_threads
                        and row.get("seed") == 1):
                    row["metrics"] = dict(row["metrics"])
                    row["metrics"]["counts"] = dict(row["metrics"]["counts"])
                    row["metrics"]["counts"]["naive_reads"] += 1
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                self.assertEqual(counts_identical(changed_shared_count, "parallelmax", "direct",
                                                   max_threads), r"\PH{TBD}")
            self.assertIn("counts differ at seed 1", stderr.getvalue())
            missing_pair = [row for row in direct_e8 if not (
                row.get("engine") == "parallel" and row.get("threads") == max_threads
                and row.get("seed") == 20)]
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                self.assertEqual(counts_identical(missing_pair, "parallelmax", "direct", max_threads),
                                 r"\PH{TBD}")
            self.assertIn("missing expected seed pairs", stderr.getvalue())
            mismatched = [dict(row) for row in direct_e8]
            for row in mismatched:
                if (row.get("engine") == "parallel" and row.get("threads") == max_threads
                        and row.get("seed") == 1):
                    row["metrics"] = dict(row["metrics"])
                    row["metrics"]["counts"] = dict(row["metrics"]["counts"])
                    row["metrics"]["counts"]["arrivals"] += 1
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                self.assertEqual(counts_identical(mismatched, "parallelmax", "direct", max_threads),
                                 r"\PH{TBD}")
            self.assertIn("counts differ at seed 1", stderr.getvalue())

            incomplete_summary_path = synth / "analysis" / "E1_C144_direct_summary.json"
            incomplete_summary = json.loads(incomplete_summary_path.read_text(encoding="utf-8"))
            incomplete_summary["trace_complete"] = False
            incomplete_summary["trace_warnings"] = ["test trace ended before its expected tail"]
            incomplete_summary_path.write_text(json.dumps(incomplete_summary) + "\n",
                                               encoding="utf-8")
            incomplete_proc = run_figures(synth, out)
            if incomplete_proc.returncode:
                raise AssertionError("incomplete-trace figure pipeline failed:\n" +
                                     "\n".join((incomplete_proc.stdout
                                                 + incomplete_proc.stderr).splitlines()[-60:]))
            self.assertIn("incomplete trace summary E1_C144_direct_summary.json",
                          incomplete_proc.stderr)
            incomplete_numbers = (out / "numbers.tex").read_text(encoding="utf-8")
            self.assertIn(r"\newcommand{\traceInputsComplete}{no}", incomplete_numbers)

            empty = temp_root / "empty-results"
            empty_figures = temp_root / "empty-figures"
            proc = run_figures(empty, empty_figures)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("unresolved Problems", proc.stderr)
            proc = run_figures(empty, empty_figures, allow_partial=True)
            if proc.returncode:
                raise AssertionError("allowed partial no-data figures failed:\n" +
                                     "\n".join((proc.stdout + proc.stderr).splitlines()[-80:]))
            for filename in expected:
                self.assertTrue((empty_figures / filename).is_file(), filename)
            no_data_numbers = (empty_figures / "numbers.tex").read_text(encoding="utf-8")
            for macro in REQUIRED_MACROS + EXTRA_MACROS:
                if macro in {"miciusExtraLossDb", "miciusTzero", "miciusMinElevDeg"}:
                    continue  # These values come from the checked-in config.
                self.assertIn("\\newcommand{\\" + macro + "}{\\PH{TBD}}", no_data_numbers)

    def test_hygiene_pairing_duplicates_and_incomplete_placeholders(self):
        with tempfile.TemporaryDirectory(prefix="nosig-p78-hygiene-") as temp:
            temp_root = Path(temp)
            source = temp_root / "source"
            generate(source)
            source_rows = read_jsonl(next((source / "raw" / "e3").glob("*.jsonl")))

            cases = {}
            dirty = [dict(row) for row in source_rows]
            for row in dirty:
                if row.get("engine") == "serial" and row.get("config_name") == "L_direct":
                    row["git_dirty"] = True
            cases["dirty"] = dirty

            nonrelease = [dict(row) for row in source_rows]
            for row in nonrelease:
                if row.get("engine") == "serial" and row.get("config_name") == "L_direct":
                    row["build_type"] = "Debug"
            cases["nonrelease"] = nonrelease

            mixed_hash = [dict(row) for row in source_rows]
            max_threads = max(int(row["extra"]["physical_cores"]) for row in mixed_hash)
            changed = False
            for row in mixed_hash:
                if (not changed and row.get("engine") == "parallel"
                        and row.get("store") == "orderfree" and row.get("config_name") == "L_direct"
                        and row.get("threads") == max_threads and row["extra"].get("rep") == 1):
                    row["git_hash"] = "different-build"
                    changed = True
            self.assertTrue(changed)
            cases["mixed-git"] = mixed_hash

            duplicate = [dict(row) for row in source_rows]
            serial_l = next(row for row in duplicate if row.get("engine") == "serial"
                            and row.get("config_name") == "L_direct"
                            and row["extra"].get("rep") == 1)
            duplicate.append(dict(serial_l))
            cases["duplicate"] = duplicate

            incomplete = [row for row in source_rows
                          if not (row.get("config_name") == "L_direct"
                                  and row["extra"].get("rep") == 5)]
            cases["incomplete"] = incomplete

            for name, rows in cases.items():
                with self.subTest(case=name):
                    result_root = temp_root / name
                    result_root.mkdir(parents=True, exist_ok=True)
                    (result_root / "campaign.json").write_text(
                        (source / "campaign.json").read_text(encoding="utf-8"), encoding="utf-8")
                    write_jsonl(result_root / "raw" / "e3" / "synthetic.jsonl", rows)
                    out = temp_root / f"numbers-{name}"
                    proc = run_numbers(result_root, out)
                    if name == "duplicate":
                        self.assertNotEqual(proc.returncode, 0)
                        self.assertIn("duplicate selected point", proc.stderr)
                        continue
                    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                    self.assertIn("warning:", proc.stderr)
                    numbers = (out / "numbers.tex").read_text(encoding="utf-8")
                    self.assertIn(r"\newcommand{\speedupL}{\PH{TBD}}", numbers)
                    if name == "dirty":
                        self.assertIn("git_dirty=true", proc.stderr)
                        self.assertIn("synthetic.jsonl:", proc.stderr)
                    elif name == "nonrelease":
                        self.assertIn("build_type != Release", proc.stderr)
                    elif name == "mixed-git":
                        self.assertIn("campaign selection ignored", proc.stderr)
                    elif name == "incomplete":
                        self.assertIn("incomplete inputs for \\speedupL", proc.stderr)

            strict_out = temp_root / "strict-figures"
            strict = subprocess.run(
                ["uv", "run", "python", "scripts/run_target.py", "figures",
                 "--results", str(temp_root / "dirty"), "--out", str(strict_out)],
                cwd=ROOT, capture_output=True, text=True, timeout=300,
            )
            self.assertNotEqual(strict.returncode, 0)
            self.assertIn("git_dirty=true", strict.stderr)

    def test_synthetic_path_guard_and_small_ci(self):
        from _common import mean_ci
        from fig_e1_e2_why import e2_imbalance
        from write_numbers import _metadata

        self.assertIsNone(mean_ci([1.0]))
        self.assertIsNotNone(mean_ci([1.0, 2.0]))
        imbalance = e2_imbalance([{
            "rep": "1", "thread_count": "4", "events": "12",
            "thread_geo": "0", "thread_sa": "0", "thread_oracle": "0",
        }])
        self.assertEqual(imbalance[(1, 4, "geo")], 4.0)
        machine, bad = _metadata([
            {"_experiment": "E3", "hostname": "gpu4", "git_hash": "timing",
             "compiler": "GNU", "compiler_flags": "-O3",
             "extra": {"physical_cores": 16, "cpu_model": "main host"}},
            {"_experiment": "E1", "hostname": "gpu1", "git_hash": "trace",
             "compiler": "Clang", "compiler_flags": "-O0",
             "extra": {"physical_cores": 32, "cpu_model": "trace host"}},
        ])
        self.assertFalse(bad)
        self.assertEqual(machine["numCores"], 16.0)
        for protected in (ROOT / "results" / "synthetic-review-test",
                          ROOT / "paper_figs" / "synthetic-review-test"):
            with self.assertRaisesRegex(ValueError, "protected directory"):
                generate(protected)

    def test_figure_speedups_share_macro_identity_and_report_short_points(self):
        from _common import annotate_output, load_runs, speedup_point
        from fig_e3_e4_scale import _summarize, c1584_timing_note, strong_samples
        from p8_report import write_report
        from write_numbers import build_values

        with tempfile.TemporaryDirectory(prefix="nosig-p78-speedup-identity-") as temp:
            result_root = Path(temp) / "results"
            generate(result_root)
            all_rows = load_runs(result_root)
            e3 = [row for row in all_rows if row.get("_experiment") == "E3"]
            groups, issues = strong_samples(e3)
            figure_samples = groups[("C1584", "direct", "orderfree", 16)]
            point = speedup_point(e3, experiment="E3", config_name="L_direct", mode="direct",
                                  store="orderfree", sched="dynamic", threads=16)
            figure_mean = point["serial_mean"] / statistics.mean(point["parallel_walls"].values())
            self.assertAlmostEqual(_summarize(figure_samples)[0], figure_mean)
            macros = build_values(all_rows, result_root)
            self.assertAlmostEqual(macros["speedupL"][0], figure_mean)
            self.assertFalse(macros["speedupL"][1])
            self.assertFalse(issues)
            self.assertIn("15 s selected", c1584_timing_note(e3))
            self.assertIn("5/5 repetitions observed", c1584_timing_note(e3))
            self.assertIn("15 s configured", c1584_timing_note([]))
            self.assertIn("5 repetitions configured", c1584_timing_note([]))

            target = [dict(row) for row in e3
                      if row.get("config_name") == "L_direct"
                      and row.get("mode") == "direct"
                      and (row.get("engine") == "serial"
                           or (row.get("engine") == "parallel"
                               and row.get("store") == "orderfree"
                               and row.get("sched") == "dynamic"
                               and row.get("threads") == 16))]
            mixed = []
            for row in target:
                clone = dict(row)
                rep = int(clone["extra"]["rep"])
                clone["config_hash"] = "hash-A" if rep <= 3 else "hash-B"
                clone["sim_time_s"] = 15.0 if rep <= 3 else 30.0
                mixed.append(clone)
            macro_point = speedup_point(
                mixed, experiment="E3", config_name="L_direct", mode="direct",
                store="orderfree", sched="dynamic", threads=16)
            figure_groups, figure_issues = strong_samples(mixed)
            self.assertTrue(macro_point["partial"])
            self.assertEqual(macro_point["samples"], {})
            self.assertFalse(any(key[:3] == ("C1584", "direct", "orderfree")
                                 for key in figure_groups))
            self.assertTrue(any(macro_point["reason"] in issue for issue in figure_issues))

            report_rows = [row for row in all_rows if row not in target] + mixed
            report_dir = Path(temp) / "mixed-report"
            write_report(result_root, report_dir, report_rows, ROOT / "experiments.yaml")
            report = (report_dir / "REPORT.md").read_text(encoding="utf-8")
            self.assertIn("Incomplete derived points", report)
            self.assertIn(macro_point["reason"], report)

            target_key = {row.get("_source") for row in target
                          if row.get("engine") == "parallel"
                          and row.get("store") == "orderfree"
                          and row.get("sched") == "dynamic"
                          and row.get("threads") == 16
                          and int(row["extra"]["rep"]) == 5}
            short_rows = [row for row in all_rows if row.get("_source") not in target_key]
            short_groups, short_issues = strong_samples(
                [row for row in short_rows if row.get("_experiment") == "E3"])
            short_samples = short_groups[("C1584", "direct", "orderfree", 16)]
            self.assertEqual(len(short_samples), 4)
            self.assertTrue(_summarize(short_samples)[3])
            self.assertTrue(any("4/5 speedup repetitions" in issue for issue in short_issues))
            import matplotlib.pyplot as plt
            partial_figure = plt.figure(figsize=(7.0, 2.0))
            annotate_output(partial_figure, result_root, ("E3",),
                            extra_partial=bool(short_issues))
            self.assertTrue(any("PARTIAL" in text.get_text()
                                for text in partial_figure.texts))
            plt.close(partial_figure)

            short_report_dir = Path(temp) / "short-report"
            write_report(result_root, short_report_dir, short_rows, ROOT / "experiments.yaml")
            short_report = (short_report_dir / "REPORT.md").read_text(encoding="utf-8")
            self.assertIn("('L_direct', 'parallel/orderfree/dynamic/deferred', 16, 1, 5)",
                          short_report)
            self.assertIn("4/5 speedup repetitions", short_report)

    def test_bad_speedup_rows_core_budget_and_manager_metadata(self):
        from _common import (DataHygieneError, load_runs, manager_budget_info)
        from fig_e3_e4_scale import strong_samples, weak_efficiency
        from p8_report import _manager_table
        from write_numbers import _manager_workers, build_values

        with tempfile.TemporaryDirectory(prefix="nosig-p78-hygiene-review-") as temp:
            root = Path(temp)
            result_root = root / "results"
            generate(result_root)
            all_rows = load_runs(result_root)
            e3 = [row for row in all_rows if row.get("_experiment") == "E3"]
            e4 = [row for row in all_rows if row.get("_experiment") == "E4"]

            bad_e3 = dict(next(row for row in e3 if row.get("engine") == "parallel"
                               and row.get("sched") == "dynamic"))
            bad_e3["wall_s"] = "not-a-number"
            with self.assertRaisesRegex(DataHygieneError, bad_e3["_source"].replace("/", r"/")):
                strong_samples([bad_e3])

            bad_e4 = dict(next(row for row in e4 if row.get("config_name") != "W1_direct"))
            bad_e4["wall_s"] = 0.0
            with self.assertRaisesRegex(DataHygieneError, bad_e4["_source"].replace("/", r"/")):
                weak_efficiency([bad_e4])

            central_missing = [dict(row) for row in all_rows]
            removed_one_manager = False
            for row in central_missing:
                if (row.get("_experiment") == "E3" and row.get("engine") == "parallel"
                        and row.get("store") == "central" and not removed_one_manager):
                    row["extra"] = dict(row["extra"])
                    row["extra"].pop("manager_threads", None)
                    removed_one_manager = True
            central_e3 = [row for row in central_missing if row.get("_experiment") == "E3"]
            info = manager_budget_info(central_e3, "E3", "central", 16)
            self.assertIsNone(info["max_workers"])
            self.assertTrue(any("manager_threads missing" in issue for issue in info["issues"]))
            self.assertIsNone(_manager_workers(central_e3, "E3", "central", 16))
            values = build_values(central_missing, result_root)
            self.assertTrue(values["speedupCentralL"][1])
            self.assertIsNone(values["speedupCentralL"][0])
            manager_report = "\n".join(_manager_table(central_missing, 16))
            self.assertIn("manager_threads missing", manager_report)

            bad_cores = root / "bad-core-count"
            generate(bad_cores)
            raw_path = next((bad_cores / "raw" / "e3").glob("*.jsonl"))
            raw_rows = read_jsonl(raw_path)
            raw_rows[0]["extra"]["physical_cores"] = 32
            write_jsonl(raw_path, raw_rows)
            with self.assertRaisesRegex(DataHygieneError, "physical_cores mismatch"):
                load_runs(bad_cores)

    def test_superseded_make_flag_is_boolean(self):
        disabled = subprocess.run(["make", "-n", "figures", "SUPERSEDED=0"], cwd=ROOT,
                                  capture_output=True, text=True, check=True)
        enabled = subprocess.run(["make", "-n", "figures", "SUPERSEDED=1"], cwd=ROOT,
                                 capture_output=True, text=True, check=True)
        self.assertNotIn("--superseded-dry-run", disabled.stdout)
        self.assertIn("--superseded-dry-run", enabled.stdout)


class ExperimentDriverTest(unittest.TestCase):
    def setUp(self):
        self.driver = load_driver()

    def test_procfs_idle_sampling_and_wait(self):
        snapshots = iter([
            {10: (1000, 7, 100), 20: (2000, 9, 100), 30: (2000, 1, 100)},
            {10: (1000, 7, 1000), 20: (2000, 9, 104), 30: (2000, 1, 110)},
        ])
        measured = self.driver.sample_external_cpu(
            proc_reader=lambda _root: next(snapshots), interval=1.0,
            current_uid=1000, ticks_per_second=100, sleeper=lambda _seconds: None)
        self.assertAlmostEqual(measured["external_cpu_cores"], 0.14)
        self.assertAlmostEqual(measured["max_external_process_core_percent"], 10.0)
        self.assertFalse(self.driver.external_cpu_is_idle(measured)[0])

        own_user_only = iter([
            {10: (1000, 7, 0)}, {10: (1000, 7, 1000)},
        ])
        measured = self.driver.sample_external_cpu(
            proc_reader=lambda _root: next(own_user_only), interval=1.0,
            current_uid=1000, ticks_per_second=100, sleeper=lambda _seconds: None)
        self.assertTrue(self.driver.external_cpu_is_idle(measured)[0])

        samples = iter([
            {"external_cpu_cores": 0.55, "max_external_process_core_percent": 4.0,
             "external_process_count": 2, "sample_seconds": 1.0},
            {"external_cpu_cores": 0.04, "max_external_process_core_percent": 4.0,
             "external_process_count": 1, "sample_seconds": 1.0},
        ])
        with tempfile.TemporaryDirectory(prefix="nosig-idle-test-") as temp:
            sidecar = Path(temp) / "idle.jsonl"
            result = self.driver.wait_for_run_slot(
                0, "unit test", lambda _pids: (True, "load below threshold"),
                lambda: next(samples), sidecar)
            self.assertEqual(result["external_cpu_cores"], 0.04)
            records = [json.loads(line) for line in sidecar.read_text().splitlines()]
            self.assertEqual([row["type"] for row in records], ["wait"])

        calls = []
        def fake_idle(_pids):
            calls.append(True)
            return (len(calls) >= 2, "1-minute load average 0.8")
        original_sleep = self.driver.time.sleep
        self.driver.time.sleep = lambda _seconds: None
        try:
            self.driver.wait_until_idle(0, {123}, fake_idle)
        finally:
            self.driver.time.sleep = original_sleep
        self.assertEqual(len(calls), 2)

    def test_fake_binary_resumes_and_exit_three_is_skipped(self):
        with tempfile.TemporaryDirectory(prefix="nosig-p78-driver-") as temp:
            root = Path(temp)
            binary = root / "fake-nosig"
            binary.write_text("""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
def val(flag): return args[args.index(flag) + 1]
if val('--engine') == 'parallel' and os.environ.get('FAKE_PARALLEL_UNIMPLEMENTED') == '1':
    raise SystemExit(3)
row = {
 'schema': 1, 'git_hash': 'fake-build',
 'git_dirty': os.environ.get('FAKE_DIRTY') == '1',
 'build_type': os.environ.get('FAKE_BUILD_TYPE', 'Release'),
 'hostname': 'fake', 'config_hash': '0123456789abcdef', 'config_name': 'S_direct',
 'config_file': val('--config'), 'mode': 'direct', 'engine': val('--engine'),
 'store': val('--store'), 'sched': 'dynamic' if val('--engine') == 'parallel' else 'none',
 'obs': val('--obs'), 'threads': int(val('--threads')), 'seed': int(val('--seed')),
 'wall_s': 1.0, 'events': 10, 'extra': {}, 'metrics': {'counts': {'events': 10}}
}
with open(val('--out'), 'a') as f: f.write(json.dumps(row) + '\\n')
""", encoding="utf-8")
            binary.chmod(0o755)
            point = self.driver.Point("E3", "configs/S_direct.json", "serial", "serial",
                                      "none", "deferred", 1, 9, 2, False)
            spec = self.driver.read_spec()
            raw = root / "raw"
            analysis = root / "analysis"
            idle = lambda _pids: (True, "test idle")
            cpu_idle = lambda: {"external_cpu_cores": 0.0,
                               "max_external_process_core_percent": 0.0,
                               "external_process_count": 0, "sample_seconds": 1.0}
            done, skipped = self.driver.run_campaign(
                [point], spec, binary, raw, analysis, idle_wait_seconds=0,
                idle_checker=idle, process_sampler=cpu_idle,
            )
            self.assertEqual((done, skipped), (1, 0))
            lines = list((raw / "e3").glob("*.jsonl"))[0].read_text().splitlines()
            self.assertEqual(len(lines), 1)
            row = json.loads(lines[0])
            self.assertEqual(row["extra"]["rep"], 2)
            self.assertEqual(row["extra"]["variant"], point.variant)
            idle_records = [json.loads(line) for line in
                            (analysis / "idle_checks.jsonl").read_text().splitlines()]
            self.assertTrue(any(record.get("type") == "run"
                                and record.get("external_cpu_cores") == 0.0
                                for record in idle_records))

            done, skipped = self.driver.run_campaign(
                [point], spec, binary, raw, analysis, idle_wait_seconds=0,
                idle_checker=idle, process_sampler=cpu_idle,
            )
            self.assertEqual((done, skipped), (0, 1))
            self.assertEqual(len(lines), 1)

            parallel = self.driver.Point("E3", "configs/S_direct.json", "parallel",
                                         "orderfree", "dynamic", "deferred", 4, 9, 1, False)
            import os
            os.environ["FAKE_PARALLEL_UNIMPLEMENTED"] = "1"
            try:
                done, skipped = self.driver.run_campaign(
                    [parallel], spec, binary, raw, analysis, idle_wait_seconds=0,
                    idle_checker=idle, process_sampler=cpu_idle,
                )
            finally:
                os.environ.pop("FAKE_PARALLEL_UNIMPLEMENTED", None)
            self.assertEqual((done, skipped), (0, 1))

            dirty_point = self.driver.Point("E3", "configs/S_direct.json", "serial", "serial",
                                            "none", "deferred", 1, 10, 1, False)
            os.environ["FAKE_DIRTY"] = "1"
            try:
                with self.assertRaisesRegex(RuntimeError, "dirty build"):
                    self.driver.run_campaign(
                        [dirty_point], spec, binary, raw, analysis,
                        idle_wait_seconds=0, idle_checker=idle, process_sampler=cpu_idle,
                    )
                done, skipped = self.driver.run_campaign(
                    [dirty_point], spec, binary, raw, analysis,
                    allow_dirty=True, idle_wait_seconds=0, idle_checker=idle,
                    process_sampler=cpu_idle,
                )
            finally:
                os.environ.pop("FAKE_DIRTY", None)
            self.assertEqual((done, skipped), (1, 0))


if __name__ == "__main__":
    unittest.main(verbosity=2)
