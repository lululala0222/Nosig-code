#!/usr/bin/env python3
"""P5: seed-level statistical equivalence, exact two-sample KS (standard library only).

Run means are independent samples across seeds. 95% CIs use Student t; comparisons
require each mean to lie in the other sample's CI, plus KS p > .01. Ties are
handled together and the continuous-null exact KS tail is conservative with ties.
Use --smoke for the micro_race naive-bias report (no assertion about its sign).
"""
import argparse
import json
import math
import statistics
import subprocess
import sys
from pathlib import Path

from count_invariance import counts_equal, counts_of, physical_core_count


def ks_test(a, b):
    n, m = len(a), len(b)
    support = sorted(set(a + b))
    d_num = max(abs(sum(x <= v for x in a) * m - sum(x <= v for x in b) * n) for v in support)
    # Number of lattice paths staying STRICTLY inside the observed KS distance.
    paths = [[0] * (m + 1) for _ in range(n + 1)]
    paths[0][0] = 1
    for i in range(n + 1):
        for j in range(m + 1):
            if i == j == 0:
                continue
            if abs(i * m - j * n) < d_num:
                paths[i][j] = (paths[i - 1][j] if i else 0) + (paths[i][j - 1] if j else 0)
    total = math.comb(n + m, n)
    return d_num / (n * m), (total - paths[n][m]) / total


def mean_ci(values):
    n = len(values)
    if n < 2:
        raise ValueError("at least two seeds required")
    # Two-sided 95% Student-t critical values, df 1..30; expansion beyond that.
    table = [12.706205, 4.302653, 3.182446, 2.776445, 2.570582, 2.446912,
             2.364624, 2.306004, 2.262157, 2.228139, 2.200985, 2.178813,
             2.160369, 2.144787, 2.131450, 2.119905, 2.109816, 2.100922,
             2.093024, 2.085963, 2.079614, 2.073873, 2.068658, 2.063899,
             2.059539, 2.055529, 2.051831, 2.048407, 2.045230, 2.042272]
    df = n - 1
    z = 1.95996398454
    critical = table[df - 1] if df <= 30 else z + (z**3 + z) / (4 * df) + (5*z**5 + 16*z**3 + 3*z)/(96*df**2)
    mean = statistics.mean(values)
    half = critical * statistics.stdev(values) / math.sqrt(n)
    return mean, [mean - half, mean + half]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--binary", default="build/nosig")
    ap.add_argument("--configs", nargs="+", default=["configs/M_direct.json", "configs/M_memory.json"])
    ap.add_argument("--seeds", type=int, default=20)
    ap.add_argument("--threads", type=int, default=physical_core_count())
    ap.add_argument("--sim-time", type=float, default=1.)
    ap.add_argument("--stores", nargs="+", default=["orderfree", "central", "sharded", "globallock"])
    ap.add_argument("--scheds", nargs="+", default=["static-geo", "static-sa", "static-oracle", "dynamic", "dynamic-claim"])
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--pin", action="store_true", help="pin workers/managers when their combined budget fits")
    ap.add_argument("--output", help="save complete run results and statistics (outside results/raw)")
    args = ap.parse_args()
    failed = False
    report = {"arguments": vars(args), "scenarios": {}}
    for config in args.configs:
        variants = {f"{store}/{sched}": (store,sched) for store in args.stores for sched in args.scheds}
        rows = {"serial": [], **{v: [] for v in variants}}
        import tempfile
        from placement_pilot import write_pilot
        with tempfile.TemporaryDirectory(prefix="nosig-stat-pilot-") as tmp:
            for seed in range(1, args.seeds + 1):
                for variant in rows:
                    cmd = [args.binary, "--config", config, "--seed", str(seed),
                           "--sim-time", str(args.sim_time)]
                    if variant == "serial":
                        cmd += ["--engine", "serial", "--pilot"]
                    else:
                        store,sched=variants[variant]
                        # Match the physical core budget at the maximum point.
                        cfg=json.loads(Path(config).read_text())
                        managers=1 if store=="central" else (cfg.get("engine",{}).get("shards",0) or 4) if store=="sharded" else 0
                        workers=max(1,args.threads-managers)
                        pin=args.pin and workers+managers<=physical_core_count()
                        cmd += ["--engine", "parallel", "--store",store,"--threads",str(workers),"--sched",sched]
                        if not pin: cmd += ["--no-pin"]
                        if sched in ("static-sa","static-oracle"): cmd += ["--oracle-load",tmp+"/pilot.csv"]
                    if args.smoke: cmd += ["--obs", "naive"]
                    proc = subprocess.run(cmd,capture_output=True,text=True)
                    if proc.returncode: raise RuntimeError(f"{' '.join(cmd)}\n{proc.stderr}")
                    row=json.loads(proc.stdout); rows[variant].append(row)
                    if variant!="serial" and pin and not row["pinned"]:
                        raise RuntimeError("requested pinned statistical run was not pinned")
                    if variant=="serial": write_pilot(row,tmp+"/pilot.csv")
                    elif not counts_equal(counts_of(rows['serial'][-1]),counts_of(row)):
                        raise RuntimeError(f"COUNT MISMATCH {config} seed={seed} {variant}")
        comparisons = {}
        for variant in variants:
            pair={"serial":rows["serial"],"parallel":rows[variant]}
            variant_comparisons={}
            metrics = ["qber", "fidelity_deferred_mean"]
            if args.smoke:
                metrics.append("fidelity_naive_mean")
            for metric in metrics:
                values = [[r["metrics"]["outcomes"][metric] for r in pair[e]] for e in pair]
                if (metric == "fidelity_deferred_mean" and
                        all(r["mode"] == "direct" for group in pair.values() for r in group) and
                        all(v is None for group in values for v in group)):
                    # Direct mode does not mark delivered pairs; its fidelity is undefined.
                    variant_comparisons[metric] = {"applicable": False, "reason": "no finalized delivered pairs"}
                    print(f"{Path(config).stem} {variant} {metric}: not applicable (no finalized delivered pairs)", flush=True)
                    continue
                if any(v is None for group in values for v in group):
                    raise RuntimeError(f"{config}: null {metric}; increase simulation time")
                (a, aci), (b, bci) = map(mean_ci, values)
                d, pvalue = ks_test(*values)
                # Tiny round-off in the sum across workers is not physical variation.
                tol = 16 * sys.float_info.epsilon * max(1., abs(a), abs(b))
                ci_ok = aci[0] - tol <= b <= aci[1] + tol and bci[0] - tol <= a <= bci[1] + tol
                passed = ci_ok and pvalue > .01
                check = metric != "fidelity_naive_mean"
                failed |= check and not passed
                variant_comparisons[metric] = {"serial_mean": a, "serial_ci95": aci,
                    "parallel_mean": b, "parallel_ci95": bci, "ks_d": d, "ks_p": pvalue,
                    "means_in_each_others_ci": ci_ok, "required": check, "pass": passed}
                print(f"{Path(config).stem} {variant} {metric}: {json.dumps(variant_comparisons[metric], sort_keys=True)}", flush=True)
            comparisons[variant]=variant_comparisons
        report["scenarios"][config] = {"comparisons": comparisons, "runs": rows}
    if args.output:
        Path(args.output).write_text(json.dumps(report, indent=2) + "\n")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
