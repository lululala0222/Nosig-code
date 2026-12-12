#!/usr/bin/env python3
"""Count invariance check (AGENTS.md: a mismatch in counts is a bug).

For each scenario and seed, runs the simulator in several variants and requires that
`events` and everything under `metrics.counts` are identical. Outcome-based metrics
(`metrics.outcomes`) are not compared: they agree only statistically.

Variants: the serial engine twice (same seed, same result) and every store x scheduler x
thread count listed below. All variants are required, including static-SA/oracle with complete pilot files;
exit code 3 is a failure for every combination.

Standard library only, so it runs on the servers without a virtual environment.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def run(binary, config, seed, sim_time, variant, out):
    cmd = [binary, "--config", config, "--seed", str(seed), "--out", out, "--no-pin"]
    if sim_time is not None:
        cmd += ["--sim-time", str(sim_time)]
    cmd += variant
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr[-2000:])
        raise SystemExit(f"FAILED (exit {proc.returncode}): {' '.join(cmd)}")
    with open(out) as f:
        return json.loads(f.readlines()[-1])


def counts_of(result):
    return {"events": result["events"], "counts": result.get("metrics", {}).get("counts", {})}


def counts_equal(a, b):
    # Serial always records naive reads; parallel deferred runs omit this key (P3 §11).
    # All other count keys must match, including keys present on only one side.
    ac, bc = dict(a["counts"]), dict(b["counts"])
    if "naive_reads" not in ac or "naive_reads" not in bc:
        ac.pop("naive_reads", None)
        bc.pop("naive_reads", None)
    return a["events"] == b["events"] and ac == bc


def physical_core_count():
    cores = set()
    for cpu in os.sched_getaffinity(0):
        base = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
        cores.add(((base / "physical_package_id").read_text().strip(),
                   (base / "core_id").read_text().strip()))
    return len(cores)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", default="build/nosig")
    ap.add_argument("--configs", nargs="+", default=[f"configs/{size}_{mode}.json" for size in ("S", "M") for mode in ("direct", "memory")])
    ap.add_argument("--seeds", nargs="+", type=int, default=[1, 2, 3, 4, 5])
    ap.add_argument("--sim-time", type=float, default=None, help="override sim time (seconds)")
    ap.add_argument("--threads", nargs="+", type=int, default=sorted({1, 2, 8, physical_core_count()}))
    ap.add_argument("--stores", nargs="+", default=["orderfree", "central", "sharded", "globallock"])
    ap.add_argument("--scheds", nargs="+", default=["dynamic", "dynamic-claim", "static-geo", "static-sa", "static-oracle"])
    ap.add_argument("--obs", nargs="+", default=["deferred"])
    ap.add_argument("--progress", action="store_true", help="print each completed config/seed group")
    args = ap.parse_args()

    variants = [("serial", ["--engine", "serial", "--pilot"]), ("serial (repeat)", ["--engine", "serial", "--pilot"])]
    for store in args.stores:
        for sched in args.scheds:
            for t in args.threads:
                for obs in args.obs:
                    name = f"parallel {store} {sched} T={t} obs={obs}"
                    variants.append((name, ["--engine", "parallel", "--store", store, "--sched", sched,
                                            "--threads", str(t), "--obs", obs]))

    failures = 0
    compared = 0
    runs = 0
    with tempfile.TemporaryDirectory() as tmp:
        for config in args.configs:
            for seed in args.seeds:
                reference = None
                ref_name = None
                parallel_windows = None
                oracle = os.path.join(tmp, "oracle.csv")
                for name, variant in variants:
                    if "static-oracle" in variant or "static-sa" in variant:
                        variant = variant + ["--oracle-load", oracle]
                    out = os.path.join(tmp, "r.jsonl")
                    if os.path.exists(out):
                        os.unlink(out)
                    result = run(args.binary, config, seed, args.sim_time, variant, out)
                    runs += 1
                    if args.progress and runs%32==0:
                        print(f"count progress: {runs} runs, {config} seed={seed}: {name}", flush=True)
                    got = counts_of(result)
                    if reference is None:
                        reference, ref_name = got, name
                        from placement_pilot import write_pilot
                        write_pilot(result,oracle)
                    elif not counts_equal(got, reference):
                        failures += 1
                        print(f"MISMATCH {config} seed={seed}: {name} vs {ref_name}")
                        for key in sorted(set(got["counts"]) | set(reference["counts"])):
                            if key == "naive_reads" and (key not in reference["counts"] or key not in got["counts"]):
                                continue
                            a, b = reference["counts"].get(key), got["counts"].get(key)
                            if a != b:
                                print(f"    {key}: {b} (expected {a})")
                        if got["events"] != reference["events"]:
                            print(f"    events: {got['events']} (expected {reference['events']})")
                    else:
                        compared += 1
                    # Parallel runs must also agree on the number of windows.
                    if result["engine"] == "parallel":
                        if parallel_windows is None:
                            parallel_windows = (result["windows"], name)
                        elif result["windows"] != parallel_windows[0]:
                            failures += 1
                            print(f"MISMATCH {config} seed={seed}: windows {result['windows']} in {name}, "
                                  f"{parallel_windows[0]} in {parallel_windows[1]}")
                if args.progress:
                    print(f"count progress: {config} seed={seed}, {runs} runs, {failures} mismatches", flush=True)
    if failures:
        print(f"count invariance: {failures} MISMATCH(ES)")
        return 1
    print(f"count invariance ok: {compared} comparisons, {runs} executed runs, "
          f"{len(args.configs)} configs x {len(args.seeds)} seeds")
    return 0


if __name__ == "__main__":
    sys.exit(main())
