#!/usr/bin/env python3
"""Export complete serial placement pilots: strict lp,events CSV plus .sa.json sidecar."""
import argparse
import json
import subprocess
from pathlib import Path

def write_pilot(row, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('lp,events\n' + ''.join(f'{lp},{n}\n' for lp,n in enumerate(row['extra']['lp_events'])))
    sidecar = {k: row['extra'][k] for k in ('lp_memory_counts','station_pair_counts')}
    sidecar.update(seed=row['seed'], config_hash=row['config_hash'])
    Path(str(path)+'.sa.json').write_text(json.dumps(sidecar,sort_keys=True)+'\n')

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('config'); ap.add_argument('output')
    ap.add_argument('--binary', default='build/nosig'); ap.add_argument('--seed',type=int,default=1)
    ap.add_argument('--sim-time',type=float)
    args=ap.parse_args()
    cmd=[args.binary,'--config',args.config,'--seed',str(args.seed),'--pilot']
    if args.sim_time is not None: cmd+=['--sim-time',str(args.sim_time)]
    row=json.loads(subprocess.check_output(cmd,text=True))
    write_pilot(row,args.output)
if __name__=='__main__': main()
