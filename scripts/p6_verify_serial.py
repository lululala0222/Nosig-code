#!/usr/bin/env python3
"""Compare full serial metrics to a frozen pre-P6 binary, including model changes."""
import argparse, json, subprocess
from pathlib import Path
ap=argparse.ArgumentParser(description=__doc__)
ap.add_argument('--old',default='/tmp/nosig-p6-before'); ap.add_argument('--new',default='build/nosig')
ap.add_argument('--sim-time',type=float,default=.1);ap.add_argument('--output',default='results/p6_serial_equivalence.json')
args=ap.parse_args(); results=[]
for config in sorted(Path('configs').glob('*.json')):
    for seed in range(1,6):
        cmd=['--config',str(config),'--seed',str(seed),'--sim-time',str(args.sim_time)]
        a,b=[json.loads(subprocess.check_output([exe]+cmd,text=True)) for exe in (args.old,args.new)]
        assert a['events']==b['events'] and json.dumps(a['metrics'],sort_keys=True)==json.dumps(b['metrics'],sort_keys=True),(config,seed)
        results.append({'config':str(config),'seed':seed,'events':a['events'],'identical':True})
Path(args.output).write_text(json.dumps({'sim_time':args.sim_time,'comparisons':results},indent=2)+'\n')
print(f'serial before/after metrics identical: {len(results)} comparisons')
