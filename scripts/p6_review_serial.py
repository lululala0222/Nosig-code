#!/usr/bin/env python3
"""Compare serial placement-hint results, then run the default gate, under benchmark flock."""
import argparse
import copy
import gzip
import hashlib
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def canonical(row):
    return json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n"


def payload(row):
    row = copy.deepcopy(row)
    # These describe this execution/build, rather than its simulation result.
    for field in ("timestamp", "git_dirty", "wall_s", "setup_s", "phase_s"):
        row.pop(field, None)
    row["extra"].pop("events_per_s", None)
    return row


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--old", type=Path, default=Path("/tmp/nosig-p6fix-before"))
    ap.add_argument("--new", type=Path, default=ROOT / "build/nosig")
    ap.add_argument("--sim-time", type=float, default=.1)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--skip-final-check", action="store_true", help="compare serial only")
    ap.add_argument("--check-log", type=Path, default=ROOT / "results/p6_review/check_default_final.txt")
    args = ap.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    raw = [[], []]
    normalized = [[], []]
    comparisons = []
    for config in sorted((ROOT / "configs").glob("*.json")):
        for seed in range(1, 6):
            rows = []
            for i, binary in enumerate((args.old, args.new)):
                result = subprocess.run([
                    str(binary.resolve()), "--config", str(config), "--engine", "serial",
                    "--seed", str(seed), "--sim-time", str(args.sim_time),
                ], check=True, capture_output=True, text=True)
                row = json.loads(result.stdout)
                raw[i].append(result.stdout)
                normalized[i].append(canonical(payload(row)))
                rows.append(row)
            assert canonical(rows[0]["metrics"]) == canonical(rows[1]["metrics"]), (config, seed, "metrics")
            assert normalized[0][-1] == normalized[1][-1], (config, seed, "payload")
            comparisons.append({"config": config.name, "seed": seed,
                "events": rows[0]["events"], "metrics_byte_identical": True,
                "payload_byte_identical": True,
                "payload_sha256": hashlib.sha256(normalized[0][-1].encode()).hexdigest()})
    for i, label in enumerate(("before", "after")):
        (args.output / f"{label}.jsonl").write_text("".join(raw[i]))
        (args.output / f"{label}_payload.jsonl").write_text("".join(normalized[i]))
    report = {"sim_time_s": args.sim_time,
        "raw_lines_byte_identical": raw[0] == raw[1],
        "excluded_fields": ["timestamp", "git_dirty", "wall_s", "setup_s", "phase_s", "extra.events_per_s"],
        "comparisons": comparisons,
        "payload_sha256": hashlib.sha256("".join(normalized[0]).encode()).hexdigest()}
    (args.output / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    print(f"serial payload and complete metrics byte-identical: {len(comparisons)} comparisons", flush=True)
    if not args.skip_final_check:
        # The caller's flock remains held across these two active verification
        # commands. There is no idle wait or second lock acquisition between them.
        args.check_log.parent.mkdir(parents=True, exist_ok=True)
        with args.check_log.open("w") as out:
            result = subprocess.run([str(ROOT / "scripts/check.sh")], cwd=ROOT,
                                    stdout=out, stderr=subprocess.STDOUT)
        print(args.check_log.read_text(), end="", flush=True)
        report["final_default_gate"] = {"exit_code": result.returncode, "log": str(args.check_log)}
        (args.output / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
        if result.returncode:
            raise SystemExit(result.returncode)
        # Retain complete seed-level evidence before another gate can replace /tmp files.
        for name, source in (("final_default", "/tmp/nosig-check-stat.json"),
                             ("long", "/tmp/nosig-check-stat-long.json")):
            with gzip.open(args.check_log.parent / f"statistics_{name}.json.gz", "wb", compresslevel=1) as out:
                out.write(Path(source).read_bytes())


if __name__ == "__main__":
    main()
