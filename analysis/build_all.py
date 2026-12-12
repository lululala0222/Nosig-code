#!/usr/bin/env python3
"""Run each P8 output script in one uv-managed Python process."""
from __future__ import annotations

import argparse
import contextlib
import json
import io
import os
import runpy
import sys
import tempfile
from pathlib import Path

from _common import load_runs


HERE = Path(__file__).resolve().parent
SCRIPTS = (
    "fig_e1_e2_why.py", "fig_e3_e4_scale.py", "fig_e5_breakdown.py",
    "fig_e9_bias.py", "tab_e6_ablation.py", "tab_e8_correct.py",
    "tab_workloads_fill.py", "write_numbers.py", "fig_e0_sequence.py",
)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--out", type=Path, default=Path("paper_figs"))
    parser.add_argument("--campaign", type=Path,
                        help="campaign selection manifest; defaults to RESULTS/campaign.json when present")
    parser.add_argument("--experiments-spec", type=Path,
                        default=HERE.parent / "experiments.yaml")
    parser.add_argument("--strict", action="store_true",
                        help="fail after warning if any result row is dirty or non-Release")
    parser.add_argument("--allow-partial", action="store_true",
                        help="allow final-campaign figures to contain missing or partial outputs")
    parser.add_argument("--superseded-dry-run", action="store_true",
                        help="run a labelled temporary-output dry run using superseded E3 build 197a01a")
    parser.add_argument("--superseded-out", type=Path,
                        help="optional output directory for --superseded-dry-run")
    args = parser.parse_args()

    campaign_path = (args.campaign or
                     (args.results / "campaign.json" if (args.results / "campaign.json").is_file()
                      else HERE / "campaign.json")).resolve()
    output_path = args.out
    if args.superseded_dry_run:
        campaign = json.loads(campaign_path.read_text(encoding="utf-8"))
        campaign["label"] = "SUPERSEDED E3 DRY RUN (197a01a; do not cite)"
        campaign["experiments"]["E3"] = {
            "hostname": "gpu4", "git_hashes": ["197a01aa767a7e1da418d0a5998ae9271e5bea41"]}
        if args.superseded_out:
            output_path = args.superseded_out
            output_path.mkdir(parents=True, exist_ok=True)
        else:
            output_path = Path(tempfile.mkdtemp(prefix="nosig-superseded-p8-"))
        campaign_path = output_path / "campaign.superseded.json"
        campaign_path.write_text(json.dumps(campaign, indent=2) + "\n", encoding="utf-8")
        print(f"SUPERSEDED dry run output: {output_path.resolve()}", flush=True)

    os.environ["NOSIG_ANALYSIS_STRICT"] = "1" if args.strict else "0"
    os.environ["NOSIG_CAMPAIGN"] = str(campaign_path.resolve())
    os.environ["NOSIG_EXPERIMENTS_SPEC"] = str(args.experiments_spec.resolve())
    result_args = ["--results", str(args.results), "--out", str(output_path)]
    warnings = []
    for script in SCRIPTS:
        sys.argv = [str(HERE / script), *result_args]
        captured = io.StringIO()
        try:
            with contextlib.redirect_stderr(captured):
                runpy.run_path(str(HERE / script), run_name="__main__")
        finally:
            diagnostic_text = captured.getvalue()
            if diagnostic_text:
                sys.stderr.write(diagnostic_text)
                warnings.extend(line for line in diagnostic_text.splitlines()
                                if line.lstrip().startswith("warning:"))
    rows = load_runs(args.results)
    from p8_report import write_report, verify_pdfs
    report_stderr = io.StringIO()
    with contextlib.redirect_stderr(report_stderr):
        report_path = write_report(args.results, output_path, rows,
                                   args.experiments_spec, warnings)
    report_diagnostics = report_stderr.getvalue()
    if report_diagnostics:
        sys.stderr.write(report_diagnostics)
        warnings.extend(line for line in report_diagnostics.splitlines()
                        if line.lstrip().startswith("warning:"))
        write_report(args.results, output_path, rows, args.experiments_spec,
                     list(dict.fromkeys(warnings)))
    verify_pdfs(output_path)
    campaign = json.loads(campaign_path.read_text(encoding="utf-8"))
    final_campaign = "FINAL" in str(campaign.get("label", "")).upper()
    report = report_path.read_text(encoding="utf-8")
    problem_section = report.split("## Problems\n", 1)[-1]
    has_problems = any(line.startswith("- ") and line != "- None."
                       for line in problem_section.splitlines())
    if final_campaign and has_problems and not args.allow_partial:
        print("make figures: final campaign has unresolved Problems; see "
              f"{report_path}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
