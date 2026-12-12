#!/usr/bin/env python3
"""Complete C1584 pilots then two SA construction timings; run under benchmark flock."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from placement_pilot import write_pilot

ROOT=Path(__file__).resolve().parents[1]


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--output',type=Path,required=True)
    args=ap.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    for mode in ('direct','memory'):
        config=ROOT/f'configs/L_{mode}.json'
        path=args.output/f'L_{mode}-pilot.jsonl'
        if not path.exists():
            print(f'complete 60 s L_{mode} pilot',flush=True)
            subprocess.run([str(ROOT/'build/nosig'),'--config',str(config),
                '--engine','serial','--pilot','--seed','1','--sim-time','60',
                '--out',str(path)],check=True,stdout=subprocess.DEVNULL)
        row=json.loads(path.read_text().splitlines()[-1])
        assert row['sim_time_s']==60 and row['seed']==1
        pilot=args.output/f'L_{mode}.csv'
        write_pilot(row,pilot)
        for workers in (6,16):
            result=subprocess.run([str(ROOT/'build/bench/placement_setup'),str(config),
                str(pilot),str(workers)],check=True,capture_output=True,text=True)
            print(result.stdout.strip(),flush=True)
            with (args.output/'setup.jsonl').open('a') as fh: fh.write(result.stdout)


if __name__=='__main__':main()
