#!/usr/bin/env bash
# Debug/assert-enabled 1000-run micro_race stress; every run compared with serial.
set -euo pipefail
cd "$(dirname "$0")/.."
scripts/build.sh debug
python3 - "$@" <<'PY'
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
sys.path.insert(0, "scripts")
from count_invariance import counts_equal, counts_of
p = argparse.ArgumentParser()
p.add_argument("--runs", type=int, default=1000, help="runs per scheduler")
p.add_argument("--scheds", nargs="+", default=["dynamic", "dynamic-claim", "static-geo"])
p.add_argument("--sim-time", type=float, default=None, help="default: full micro_race config")
p.add_argument("--output", help="save the run count and failure-free summary")
args = p.parse_args()
common = ["build-debug/nosig", "--config", "configs/micro_race.json", "--seed", "1"]
if args.sim_time is not None:
    common += ["--sim-time", str(args.sim_time)]
def run(extra):
    proc = subprocess.run(common + extra, text=True, capture_output=True)
    if proc.returncode:
        sys.exit(f"FAILED: {proc.returncode}\n{proc.stderr}")
    result = json.loads(proc.stdout)
    if result["build_type"] != "Debug" or "-UNDEBUG" not in result["compiler_flags"]:
        sys.exit("race stress requires Debug with assertions")
    return result
serial = run(["--engine", "serial"])
windows = None
per_scheduler = {}
for sched in args.scheds:
    started = time.monotonic()
    for i in range(args.runs):
        obs = ("deferred", "naive")[i % 2]
        result = run(["--engine", "parallel", "--threads", "8", "--no-pin", "--sched", sched, "--obs", obs])
        if not counts_equal(counts_of(serial), counts_of(result)):
            sys.exit(f"COUNT MISMATCH run={i + 1} sched={sched} obs={obs}")
        if windows is not None and windows != result["windows"]:
            sys.exit(f"WINDOW MISMATCH run={i + 1} sched={sched}")
        windows = result["windows"]
        if (i + 1) % 100 == 0:
            print(f"race stress {sched}: {i + 1}/{args.runs} passed ({time.monotonic()-started:.1f}s)", flush=True)
    per_scheduler[sched] = args.runs
summary = {"passed": args.runs * len(args.scheds), "per_scheduler": per_scheduler,
           "threads": 8, "pin": False, "events_per_run": serial["events"],
           "counts": serial["metrics"]["counts"], "windows": windows, "sim_time_s": serial["sim_time_s"]}
print(json.dumps(summary), flush=True)
if args.output:
    Path(args.output).write_text(json.dumps(summary, indent=2) + "\n")
PY
