#!/usr/bin/env python3
"""Run Makefile target actions directly when GNU make is unavailable.

Every Makefile recipe dispatches here by target name, so this module is the shared
target table and can also be invoked directly from Python.
"""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TARGETS = {
    "generate-configs", "exp-dry-run", "all-experiments", "figures", "test-analysis", "psq-compare",
    "e1", "e2", "e3", "e4", "e5", "e6", "e7", "e8", "e9",
}


def run(command: list[str]) -> int:
    print("+ " + " ".join(command), flush=True)
    return subprocess.run(command, cwd=ROOT, check=False).returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=sorted(TARGETS))
    parser.add_argument("--python", default="python3")
    parser.add_argument("--uv", default="uv")
    parser.add_argument("--exp", default="scripts/exp.py")
    parser.add_argument("--results", default="results")
    parser.add_argument("--out", default="paper_figs")
    parser.add_argument("--host", help="PSQ comparison output filename prefix")
    parser.add_argument("--campaign", help="PSQ comparison campaign ID")
    parser.add_argument("--no-strict", action="store_true",
                        help="allow dirty/non-Release lines to be dropped with warnings")
    parser.add_argument("--allow-partial", action="store_true",
                        help="allow final-campaign figure generation with unresolved Problems")
    parser.add_argument("--superseded-dry-run", action="store_true",
                        help="render to /tmp using the superseded E3 build for pipeline review")
    args = parser.parse_args(argv)

    generate = [args.python, "scripts/gen_configs.py"]
    experiment = [args.python, args.exp]
    if args.target == "generate-configs":
        return run(generate)
    if args.target == "figures":
        command = [args.uv, "run", "python", "analysis/build_all.py",
                   "--results", args.results, "--out", args.out]
        if not args.no_strict:
            command.append("--strict")
        if args.allow_partial:
            command.append("--allow-partial")
        if args.superseded_dry_run:
            command.append("--superseded-dry-run")
        return run(command)
    if args.target == "test-analysis":
        return run([args.uv, "run", "python", "analysis/test_analysis.py"])
    if args.target == "psq-compare":
        command = [args.python, "analysis/psq_compare.py", "--input-dir", args.results,
                   "--out", str(Path(args.out) / "rebuttal")]
        if args.host:
            command.extend(["--host", args.host])
        if args.campaign:
            command.extend(["--campaign", args.campaign])
        return run(command)
    if args.target == "exp-dry-run":
        code = run(generate)
        return code if code else run([*experiment, "--dry-run"])
    if args.target == "all-experiments":
        code = run(generate)
        return code if code else run(experiment)
    if args.target == "e6":
        code = run(generate)
        return code if code else run([*experiment, "--experiment", "E5"])
    code = run(generate)
    if code:
        return code
    return run([*experiment, "--experiment", args.target.upper()])


if __name__ == "__main__":
    raise SystemExit(main())
