#!/usr/bin/env python3
"""Generate the experiment-only configs from the checked-in base scenarios."""

from __future__ import annotations

import copy
import argparse
import json
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "configs" / "generated"
CUTOFFS_MS = (10, 20, 50, 100, 200)
RATES_HZ = (10_000_000, 30_000_000, 100_000_000, 300_000_000,
            1_000_000_000, 3_000_000_000, 10_000_000_000)


def load(name: str) -> dict:
    return json.loads((ROOT / "configs" / f"{name}.json").read_text())


def physical_cores(host: str | None = None) -> int:
    command = ["lscpu", "-p=CPU,CORE,SOCKET,ONLINE"]
    if host:
        command = ["ssh", "-F", str(Path.home() / ".ssh" / "config"),
                   "-o", "BatchMode=yes", host, " ".join(command)]
    output = subprocess.run(
        command,
        check=True, capture_output=True, text=True,
    ).stdout
    online = set()
    for line in output.splitlines():
        if not line or line.startswith("#"):
            continue
        cpu, core, socket, *rest = line.split(",")
        if rest and rest[0] == "N":
            continue
        online.add((socket, core))
    if not online:
        raise RuntimeError("lscpu -p reported no online physical cores")
    return len(online)


def thread_scales(max_threads: int) -> tuple[int, ...]:
    values = []
    n = 1
    while n <= max_threads:
        values.append(n)
        n *= 2
    return tuple(sorted(set(values + [max_threads])))


def save(name: str, config: dict, output_dir: Path = OUT) -> None:
    target = output_dir / f"{name}.json"
    target.write_text(json.dumps(config, indent=2) + "\n")


def generate(host: str | None = None, physical_core_count: int | None = None,
             output_dir: Path = OUT) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    generated: list[Path] = []
    cores = physical_cores(host) if physical_core_count is None else int(physical_core_count)
    if cores < 1:
        raise ValueError("physical core count must be positive")
    threads = thread_scales(cores)
    wanted = set(threads)
    for old in output_dir.glob("W*_*.json"):
        try:
            old_threads = int(old.stem[1:old.stem.index("_")])
        except (ValueError, IndexError):
            continue
        if old_threads not in wanted:
            old.unlink()

    # Weak scaling: W<T> keeps the C528 constellation and stations of M and scales the
    # pair-source rate by T / max_threads, so events per lookahead window (and hence the work
    # per thread per window) stay constant (events are linear in the rate, see E7).
    # W<max_threads> is M itself.
    for mode in ("direct", "memory"):
        base = load(f"M_{mode}")
        base_rate = float(base.get("source", {}).get("rate_hz", 1.0e9))
        for thread_count in threads:
            cfg = copy.deepcopy(base)
            cfg["name"] = f"W{thread_count}_{mode}"
            cfg.setdefault("source", {})["rate_hz"] = base_rate * thread_count / max(threads)
            generated.append(output_dir / f"{cfg['name']}.json")
            save(cfg["name"], cfg, output_dir)

    long_run = load("M_direct")
    long_run["name"] = "M_long"
    long_run["sim_time_s"] = 600.0
    long_run["source"] = {"rate_hz": 1.0e7}
    save("M_long", long_run, output_dir)
    generated.append(output_dir / "M_long.json")

    for rate in RATES_HZ:
        cfg = load("M_direct")
        cfg["name"] = f"E7_M_direct_R{rate}"
        cfg.setdefault("source", {})["rate_hz"] = rate
        save(cfg["name"], cfg, output_dir)
        generated.append(output_dir / f"{cfg['name']}.json")

    # P3 supplies the canonical race config. Keep a valid small memory config as
    # a scaffold until that file exists; regeneration then uses the canonical file.
    race_path = ROOT / "configs" / "micro_race.json"
    if race_path.exists():
        race = json.loads(race_path.read_text())
    else:
        race = {
            "name": "micro_race",
            "mode": "memory",
            "sim_time_s": 10.0,
            "constellation": {
                "planes": 1,
                "sats_per_plane": 1,
                "phasing": 0,
                "altitude_km": 550.0,
                "inclination_deg": 53.0,
            },
            "ground": {
                "min_gs_km": 10.0,
                "regions": [
                    {"name": "race", "lat_deg": 0.0, "lon_deg": 0.0,
                     "radius_km": 10.0, "count": 3}
                ],
            },
            "source": {"rate_hz": 100_000.0},
            "station": {"memories": 16, "cutoff_ms": 50.0},
        }
    for base_name, base_config in (("micro_race", race),
                                   ("M_memory", load("M_memory"))):
        for cutoff in CUTOFFS_MS:
            cfg = copy.deepcopy(base_config)
            cfg["mode"] = "memory"
            cfg["name"] = f"E9_{base_name}_tau{cutoff}"
            cfg.setdefault("station", {})["cutoff_ms"] = float(cutoff)
            if base_name == "M_memory":
                # 15 simulated seconds keep the 20-seed x 2-obs x 2-engine grid affordable;
                # E9 measures outcome bias, not wall time.
                cfg["sim_time_s"] = 15.0
            save(cfg["name"], cfg, output_dir)
            generated.append(output_dir / f"{cfg['name']}.json")

    return generated


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lscpu-host", help="read physical cores over SSH for local config preparation")
    parser.add_argument("--physical-cores", type=int,
                        help="override host discovery (primarily for deterministic checks)")
    parser.add_argument("--out-dir", type=Path, default=OUT,
                        help="output directory (defaults to configs/generated)")
    args = parser.parse_args()
    paths = generate(args.lscpu_host, args.physical_cores, args.out_dir)
    print(f"generated {len(paths)} configs under {args.out_dir}")
