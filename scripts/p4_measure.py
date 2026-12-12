#!/usr/bin/env python3
"""Reproducible P4 development measurements; all intermediate JSON goes outside repo."""
import argparse
import csv
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]

def run(config, out, binary):
    line = subprocess.check_output([str(binary), '--config', str(config), '--seed', '1'], text=True)
    out.write_text(line)
    return json.loads(line)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('task', choices=['calibrate', 'done'])
    parser.add_argument('--scratch', type=Path, default=Path('/tmp/nosig-p4'))
    parser.add_argument('--binary', type=Path, default=ROOT/'build/nosig')
    args = parser.parse_args()
    args.scratch.mkdir(parents=True, exist_ok=True)
    rows = []
    scenarios = [f'{s}_{m}' for s in ['S','M','L'] for m in ['direct','memory']] + ['M_long','micius','micro_race']
    cases = [str(m) for m in [16,64,256,1024,4096,16384]] if args.task == 'calibrate' else scenarios
    for case in cases:
        config = ROOT/'configs'/f'{case}.json'
        if args.task == 'calibrate':
            c = json.loads((ROOT/'configs/M_memory.json').read_text())
            c['sim_time_s'] = 5
            c['station'] = {'memories': int(case)}
            config = args.scratch/f'M_memory_{case}.json'
            config.write_text(json.dumps(c))
        runs = []
        for rep in [1,2]:
            out = args.scratch/f'{args.task}_{case}_{rep}.json'
            r = json.loads(out.read_text()) if out.exists() else run(config,out,args.binary)
            runs.append(r)
        assert runs[0]['metrics'] == runs[1]['metrics'], case
        r = runs[0]; counts = r['metrics']['counts']; outcomes = r['metrics']['outcomes']
        mean = sum(x['wall_s'] for x in runs)/2
        row = dict(case=case, sim_s=r['sim_time_s'], events=r['events'], wall_1=runs[0]['wall_s'],
                   wall_2=runs[1]['wall_s'], wall_mean=mean, events_s=r['events']/mean,
                   events_window=r['metrics']['derived']['events_per_window'],
                   dropped_fraction=counts['discards_no_memory']/counts['arrivals'] if counts['arrivals'] else 0,
                   swaps_attempted=counts['swaps_attempted'], swaps_succeeded=counts['swaps_succeeded'],
                   delivered_halves=counts['delivered_halves'], delivered_pairs=counts['delivered_pairs'],
                   delivered_both=counts['delivered_both'],
                   both_fraction=counts['delivered_both']/counts['delivered_pairs'] if counts['delivered_pairs'] else 0,
                   fidelity_deferred=outcomes['fidelity_deferred_mean'], fidelity_naive=outcomes['fidelity_naive_mean'],
                   sifted_bits=counts['sifted_bits'], qber=outcomes['qber'])
        rows.append(row)
        print(json.dumps(row), flush=True)
    target = ROOT/'results/analysis'/f'P4_{args.task}.csv'
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open('w') as out:
        writer = csv.DictWriter(out,lineterminator="\n",fieldnames=rows[0].keys()); writer.writeheader(); writer.writerows(rows)
    if args.task == 'done':
        commit = subprocess.check_output(['git','rev-parse','--short','HEAD'],cwd=ROOT,text=True).strip()+'+p4wip'
        with (ROOT/'results/perf_log.csv').open('a') as out:
            writer = csv.writer(out,lineterminator="\n")
            for row in rows:
                writer.writerow([commit,'Index station memories and use one hub per satellite in memory mode',row['case'],1,
                                 row['wall_1'],row['wall_2'],row['wall_mean'],1,row['events_s'],
                                 f"P4 local development; seed 1; sim {row['sim_s']}s; byte-identical metrics"])
if __name__ == '__main__':
    main()
