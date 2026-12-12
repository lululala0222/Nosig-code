#!/usr/bin/env python3
"""Generate P4 traces in scratch, then the analysis CSVs; seed 1, one trace per case."""
import argparse
import csv
import json
from pathlib import Path
import subprocess
ROOT = Path(__file__).resolve().parents[1]

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scratch',type=Path,default=Path('/tmp/nosig-p4/traces'))
    parser.add_argument('--only',choices=['e1','e2','all'],default='all')
    args=parser.parse_args(); args.scratch.mkdir(parents=True,exist_ok=True)
    output=ROOT/'results/analysis'; output.mkdir(parents=True,exist_ok=True)
    manifest=[]; summaries=[]
    cases=[(s,m) for s in ['S','M','L'] for m in ['direct','memory']] if args.only!='e2' else []
    for scenario,mode in cases:
        source=ROOT/f'configs/{scenario}_{mode}.json'
        config=json.loads(source.read_text())
        cap={'S':config['sim_time_s'],'M':(3.0 if mode=='direct' else 2.8),'L':(1.0 if mode=='direct' else .5)}[scenario]
        config['trace']={'max_ops_time_s':cap,'bin_ms':10}
        # The E1 workload is the same seed-1 prefix; avoid simulating an unused tail.
        config['sim_time_s']=cap
        target=args.scratch/f'{scenario}_{mode}'; target.mkdir(exist_ok=True)
        config_path=target/'config.json'; config_path.write_text(json.dumps(config,indent=2)+'\n')
        result_path=target/'result.json'
        if not result_path.exists():
            with result_path.open('w') as out:
                subprocess.run([str(ROOT/'build/nosig'),'--config',str(config_path),'--seed','1','--trace',str(target)],stdout=out,check=True)
        result=json.loads(result_path.read_text())
        op_bytes=(target/'ops.csv.gz').stat().st_size
        if op_bytes>300_000_000: raise RuntimeError(f'{target}: op trace {op_bytes} exceeds 300 MB; reduce cap')
        label={'S':'C144','M':'C528','L':'C1584'}[scenario]
        csv_path=output/f'E1_{label}_{mode}.csv'
        summary=json.loads(subprocess.check_output([str(ROOT/'build/strict_bound'),str(target),str(csv_path),label,mode],text=True))
        summaries.append(summary)
        manifest.append(dict(scenario=label,mode=mode,seed=1,rep=1,max_ops_time_s=cap,sim_time_s=cap,
                             lookahead_ns=result['lookahead_ns'],ops_compressed_bytes=op_bytes,events=result['events'],
                             compiler=result['compiler'],config_hash=result['config_hash'],source_config=str(source.relative_to(ROOT))))
        print(json.dumps(summary),flush=True)
    if cases:
        with (output/'P4_trace_manifest.csv').open('w') as out:
            writer=csv.DictWriter(out,lineterminator="\n",fieldnames=manifest[0].keys()); writer.writeheader(); writer.writerows(manifest)
        (output/'P4_E1_summary.json').write_text(json.dumps(summaries,indent=2)+'\n')
    if args.only!='e1':
        config=json.loads((ROOT/'configs/M_long.json').read_text())
        config['trace']={'max_ops_time_s':1e-9,'bin_ms':10}
        target=args.scratch/'M_long'; target.mkdir(exist_ok=True)
        config_path=target/'config.json'; config_path.write_text(json.dumps(config,indent=2)+'\n')
        result_path=target/'result.json'
        if not result_path.exists():
            with result_path.open('w') as out:
                subprocess.run([str(ROOT/'build/nosig'),'--config',str(config_path),'--seed','1','--trace',str(target)],stdout=out,check=True)
        summary=subprocess.check_output([str(ROOT/'build/imbalance'),str(target),str(output)],text=True)
        (output/'P4_E2_summary.json').write_text(summary)
        print(summary,flush=True)
if __name__=='__main__': main()
