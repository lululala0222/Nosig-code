#!/usr/bin/env python3
"""Recompute E1 summary/distribution from existing CSVs using complete windows only."""
import csv,json
from pathlib import Path
root=Path('results/analysis')
summary=[];distribution=[]
for path in sorted(root.glob('E1_*.csv')):
    rows=list(csv.DictReader(path.open()))
    selected=[r for r in rows if not int(r.get('partial','0')) and int(r['window_events'])]
    n=sum(int(r['window_events']) for r in selected)
    weighted=sum(int(r['window_events'])**2/int(r['largest_component_events']) for r in selected)
    maximum=sum(int(r['largest_component_events']) for r in selected)
    scenario,mode=rows[0]['scenario'],rows[0]['mode']
    summary.append(dict(scenario=scenario,mode=mode,events=n,event_weighted_mean_bound=weighted/n,
        event_weighted_mean_share=maximum/n,mean_share=sum(int(r['largest_component_events'])/int(r['window_events']) for r in selected)/len(selected)))
    values=sorted(int(r['window_events'])/int(r['largest_component_events']) for r in selected)
    def q(p):
        x=(len(values)-1)*p;i=int(x);return values[i]+(values[min(i+1,len(values)-1)]-values[i])*(x-i)
    distribution.append(dict(scenario=scenario,mode=mode,windows=sum(not int(r['partial']) for r in rows),nonempty_windows=len(selected),
        bound_min=values[0],bound_p05=q(.05),bound_p50=q(.5),bound_p95=q(.95),bound_max=values[-1]))
(root/'P4_E1_summary.json').write_text(json.dumps(summary,indent=2)+'\n')
with (root/'P4_E1_distribution.csv').open('w') as out:
    writer=csv.DictWriter(out,fieldnames=list(distribution[0]),lineterminator='\n');writer.writeheader();writer.writerows(distribution)
