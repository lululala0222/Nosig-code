#!/usr/bin/env python3
"""Two-run sharded review matrix through bench.sh; invoke under nosig-bench.lock."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--binary", type=Path, required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="nosig-shard-bench-") as tmp:
        for mode in ("direct", "memory"):
            for shards in (1, 2, 4):
                cfg = json.loads((ROOT / f"configs/M_{mode}.json").read_text())
                cfg.setdefault("engine", {})["shards"] = shards
                config = Path(tmp) / f"M_{mode}.json"
                config.write_text(json.dumps(cfg))
                output = args.output / f"{args.label}-M_{mode}-k{shards}.jsonl"
                subprocess.run([
                    str(ROOT / "scripts/bench.sh"), "-b", str(args.binary.resolve()),
                    "-s", "sharded", "-p", "dynamic", "-t", "2",
                    "-d", f"P6 review {args.label} sharded manager protocol",
                    "-n", f"shards={shards}; workers=2; review development measurement",
                    "-o", str(output.resolve()), str(config), "2",
                ], cwd=ROOT, check=True)


if __name__ == "__main__":
    main()
