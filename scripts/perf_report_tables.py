#!/usr/bin/env python3
"""Regenerate development performance tables and validate the retained run matrix."""
import json
from pathlib import Path
from statistics import mean

root=Path(__file__).resolve().parents[1]
def read(name):
    return [json.loads(line) for line in (root/'results'/name).read_text().splitlines() if line.strip()]
def points(rows,engine,threads):
    result=[r for r in rows if r['engine']==engine and r['threads']==threads]
    assert len(result)==2,(engine,threads,len(result))
    return result
def wall(rows,engine,threads): return mean(r['wall_s'] for r in points(rows,engine,threads))
def table(headers,rows):
    return '\n'.join(['| '+' | '.join(headers)+' |','|'+'---|'*len(headers)]+
                     ['| '+' | '.join(map(str,r))+' |' for r in rows])

out=[]
full={}
validation={}
for mode in ['direct','memory']:
    before=read(f'perf_final_before_{mode}_60.jsonl')
    after=read(f'perf_best_{mode}_60.jsonl')
    rejected=read(f'perf_final_after_{mode}_60.jsonl')
    for rows in [before,after,rejected]: assert len(rows)==6
    full[mode]=(before,after)
    reference=before[0]
    counts=dict(reference['metrics']['counts']);counts.pop('naive_reads',None)
    for r in before+after+rejected:
        c=dict(r['metrics']['counts']);c.pop('naive_reads',None)
        assert c==counts and r['events']==reference['events']
        assert r['extra']['lp_events']==reference['extra']['lp_events']
    windows={r['windows'] for r in before+after+rejected if r['engine']=='parallel'}
    assert len(windows)==1
    serial=[r['metrics'] for r in before+after+rejected if r['engine']=='serial']
    assert all(json.dumps(m,sort_keys=True,separators=(',',':'))==json.dumps(serial[0],sort_keys=True,separators=(',',':')) for m in serial)
    for r in after:
        if r['engine']!='parallel': continue
        samples=r['extra']['wait_samples']
        assert sum(s['calls'] for s in samples)==r['extra']['lock_stats']['acquisitions']
        for w,s in enumerate(samples):
            assert s['calls']//64<=s['samples']<=(s['calls']+63)//64
            assert s['unclamped_s']==r['extra']['wait_unclamped_s'][w]
    validation[mode]={'full_rows':18,'events':reference['events'],'parallel_windows':windows.pop(),
                      'counts_equal':True,'lp_events_equal':True,'serial_metrics_byte_identical':True,
                      'sampler_counts_valid':True}

out+=['### Final full-horizon comparison','',
      '60 simulated seconds, seed 1, two Release runs per point. All times are means in seconds.','']
rows=[]
for mode,(before,after) in full.items():
    sb=wall(before,'serial',1);sa=wall(after,'serial',1)
    pb=wall(before,'parallel',1);pa=wall(after,'parallel',1)
    b6=wall(before,'parallel',6);a6=wall(after,'parallel',6)
    ratio=pa/sa;limit=1.05 if mode=='direct' else 1.15
    validation[mode].update(p1_serial_ratio=ratio,p1_target=limit,p1_pass=ratio<=limit,
                            six_thread_before_s=b6,six_thread_after_s=a6,six_thread_pass=a6<=b6)
    rows.append([f'M_{mode}',f'{sb:.6f}',f'{sa:.6f}',f'{pb:.6f}',f'{pa:.6f}',f'{b6:.6f}',f'{a6:.6f}',f'{ratio:.4f}',f'{b6/a6:.3f}x',
                 'PASS' if ratio<=limit and a6<=b6 else 'SEE TEXT'])
out+=[table(['Scenario','Serial before','Serial after','P1 before','P1 after','P6 before','P6 after','P1 / serial after','P6 gain','Targets'],rows),'']

out+=['### Phase attribution and scaling','',
      'The following controlled scaling matrices use a 2 s prefix, two runs per point. Phase entries are fractions of workers × wall; efficiency is parallel-1 wall / (workers × wall). Full-horizon endpoints are above. Old lock estimates use the original periodic sampler; compare event + lock together for phase-A cost.','']
for mode in ['direct','memory']:
    out += [f'#### M_{mode}','']
    lines=[]
    for label,name in [('Before',f'perf_before_{mode}_2.jsonl'),('After',f'perf_final_after_{mode}_2.jsonl')]:
        data=read(name);serial=wall(data,'serial',1);p1=wall(data,'parallel',1)
        for t in [1,2,4,6]:
            runs=points(data,'parallel',t);w=mean(r['wall_s'] for r in runs)
            phases=[mean(r['phase_s'][p] for r in runs)/(t*w) for p in ['event','lock','barrier','drain','observe','sched']]
            lines.append([label,t,f'{w:.6f}',f'{serial/w:.3f}x',f'{p1/(t*w):.1%}',*[f'{p:.2%}' for p in phases]])
    out += [table(['Variant','Workers','Wall s','Speedup','Efficiency','Event','Lock','Barrier','Drain','Observe','Sched'],lines),'']

out+=['### Full 60 s phase endpoints','',
      'The acceptance runs provide the following independent full-horizon phase budgets, as fractions of workers × wall.','']
rows=[]
for mode,(before,after) in full.items():
    for label,data in [('Before',before),('After',after)]:
        for t in [1,6]:
            rr=points(data,'parallel',t);w=mean(r['wall_s'] for r in rr)
            phases=[mean(r['phase_s'][p] for r in rr)/(t*w) for p in ['event','lock','barrier','drain','observe','sched']]
            rows.append([f'M_{mode}',label,t,*[f'{p:.2%}' for p in phases]])
out += [table(['Scenario','Variant','Workers','Event','Lock','Barrier','Drain','Observe','Sched'],rows),'']

out+=['### Exact round statistics after the change','',
      'Ratios sum per-round maxima and divide by summed per-round means. All rounds contribute; 100-window samples are additional detail, not the source of these averages.','']
rows=[]
for mode in ['direct','memory']:
    for horizon in [2,60]:
        data=read(f'perf_best_{mode}_60.jsonl' if horizon==60 else f'perf_final_after_{mode}_2.jsonl')
        for t in ([1,2,4,6] if horizon==2 else [1,6]):
            runs=points(data,'parallel',t);s=[r['extra']['round_stats'] for r in runs]
            rows.append([f'M_{mode}',horizon,t,runs[0]['windows'],f"{mean(x['events_mean'] for x in s):.1f}",
                         f"{mean(x['active_lps_mean'] for x in s):.1f}",
                         f"{mean(x['empty_lp_visits']/x['lp_visits'] for x in s):.1%}",
                         f"{mean(x['max_mean_worker_events'] for x in s):.3f}",
                         f"{mean(x['max_mean_worker_phase_a'] for x in s):.3f}"])
out += [table(['Scenario','Horizon s','Workers','Rounds','Events / round','Active LPs / round','Empty visits','Max / mean events','Max / mean phase A'],rows),'']

out+=['### Matched scoped profiles before and after','',
      '0.5 s prefix, one worker, two-run means of raw inclusive sampled seconds. The serial column uses its global radix queue. The binary and LP-radix columns use identical diagnostic scope code. Nested rows overlap and contain clock tax; they must not be added as a phase budget.','']
for mode in ['direct','memory']:
    binary=read(f'perf_profile_binary_{mode}.jsonl');radix=read(f'perf_profile_radix_{mode}.jsonl')
    sets=[points(binary,'serial',1),points(binary,'parallel',1),points(radix,'parallel',1)]
    out += [f'#### M_{mode}','']
    rows=[]
    for label,keys in [('Queue push',None),('Queue pop',None),('Queue peek / redistribution',None),
                       *[(p,[p]) for p in ['outbox','claim','idle_visit','minimum_scan','allocate','release','lock','lock_live','local_op','merge','create','apply','bsm']]]:
        values=[]
        for index,runs in enumerate(sets):
            if keys is None:
                suffix={'Queue push':'push','Queue pop':'pop','Queue peek / redistribution':'peek'}[label]
                actual=[('queue_' if index==1 else 'radix_')+suffix]
            else: actual=keys
            value=mean(sum(r['extra']['profile'][0][k]['inclusive_s'] for k in actual) for r in runs)
            values.append(f'{value:.6f}' if value else '—')
        rows.append([label,*values])
    out += [table(['Span','Serial','Parallel binary','Parallel LP radix'],rows),'']

out+=['### Instrumentation overhead','',
      'Three pairs of two-run means per scenario, 60 s horizon, six workers. Pair order is on/off, off/on, on/off. The serial references are reused; only parallel times enter the overhead calculation.','']
rows=[]
for mode in ['direct','memory']:
    on=[];off=[]
    for pair in [1,2,3]:
        a=wall(read(f'perf_instrument_{mode}_{pair}_on.jsonl'),'parallel',6)
        b=wall(read(f'perf_instrument_{mode}_{pair}_off.jsonl'),'parallel',6)
        on.append(a);off.append(b)
        rows.append([f'M_{mode}',pair,f'{a:.6f}',f'{b:.6f}',f'{a/b-1:.3%}'])
    overhead=mean(on)/mean(off)-1
    rows.append([f'M_{mode}','All pairs',f'{mean(on):.6f}',f'{mean(off):.6f}',f'{overhead:.3%}'])
    validation[mode]['instrumentation_overhead']=overhead
    validation[mode]['instrumentation_pass']=overhead<.03
out += [table(['Scenario','Pair','On s','Off s','Overhead'],rows),'']

gate=root/'results/perf_gate_summary.json'
if gate.exists(): validation['gate']=json.loads(gate.read_text())
brackets={}
for part in ['before','after']:
    brackets[part]=wall(read(f'perf_bracket_direct_{part}.jsonl'),'parallel',6)
brackets['mean']=mean(brackets.values())
for setting in ['on','off']:
    brackets[f'final_{setting}_mean']=mean(wall(read(f'perf_instrument_direct_{pair}_{setting}.jsonl'),'parallel',6) for pair in [1,2,3])
validation['brackets']=brackets

(root/'results/perf_validation.json').write_text(json.dumps(validation,indent=2)+'\n')
Path('/tmp/nosig-perf-tables.md').write_text('\n'.join(out))
print(json.dumps(validation,indent=2))
