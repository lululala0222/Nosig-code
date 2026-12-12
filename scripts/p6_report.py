#!/usr/bin/env python3
"""Fill P6 report tables from saved development runs; no hand-entered timings."""
import json,statistics,subprocess
from collections import defaultdict
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def read(name):
    p=ROOT/'results'/name
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []
def mean(rows,key):return statistics.mean(r[key] for r in rows)
def table(headers,rows):
    return '| '+' | '.join(headers)+' |\n|'+ '|'.join(['---']*len(headers))+'|\n'+''.join('| '+' | '.join(map(str,row))+' |\n' for row in rows)
rows=read('p6_measurements.jsonl');old=read('p6_old_baseline.jsonl');legacy=read('p6_legacy_baseline.jsonl')
out=['\n\n## Measured results\n\nAll matrix/baseline points below use seed 1, 2 simulated seconds, and the mean of two Release runs. Phase seconds are sums across workers, with waiting separated from event processing. Managers are additional cores. Full per-run JSON and CSV rows are retained; no values come from a paper draft.\n\n']
baselines=[]
for scenario in ('M_direct','M_memory'):
    select=lambda data,engine:[r for r in data if r['config_name']==scenario and r['engine']==engine]
    before=select(old,'serial')[-2:];before_p=select(old,'parallel')[-2:]
    after=select(rows,'serial')[-2:];one=[r for r in select(rows,'parallel') if r['threads']==1][-2:]
    retained=select(legacy,'serial')[-2:]
    assert all(len(g)==2 for g in (before,before_p,after,one,retained))
    baselines.append([scenario,*[f'{mean(g,"wall_s"):.6f}' for g in (before,before_p,retained,after,one)],f'{mean(after,"wall_s")/mean(one,"wall_s"):.4f}'])
out.append(table(['Scenario','Before serial s','Before parallel/1 s','Old heap + optimized model s','New serial s','New parallel/1 s','New serial / parallel-1'],baselines))
# Prefer full-horizon evidence for the Part A target whenever available.
full=[]
for scenario,new_name,old_name in [('M_direct','p6_full_direct.jsonl','p6_full_old_direct.jsonl'),('M_memory','p6_full_memory.jsonl','p6_full_old_memory.jsonl')]:
    new=read(new_name);before=read(old_name)
    ns=([r for r in read('p6_padding.jsonl') if r['engine']=='serial'][-2:] if scenario=='M_direct' else [r for r in new if r['engine']=='serial'][-2:])
    np=[r for r in new if r['engine']=='parallel'][-2:]
    bs=[r for r in before if r['engine']=='serial'][-2:];bp=[r for r in before if r['engine']=='parallel'][-2:]
    if not all(len(g)==2 for g in (ns,np,bs,bp)): continue
    assert ns[0]['metrics']==ns[1]['metrics']==bs[0]['metrics']==bs[1]['metrics'],scenario
    full.append([scenario,*[f'{mean(g,"wall_s"):.6f}' for g in (bs,bp,ns,np)],f'{mean(ns,"wall_s")/mean(np,"wall_s"):.4f}'])
if full:
    out.append('\nFull 60 s Part A check (two rounds, complete metrics byte-identical between frozen and optimized serial):\n\n')
    out.append(table(['Scenario','Before serial s','Before parallel/1 s','New serial s','New parallel/1 s','New ratio'],full))
out.append('\nThe serial/one-worker ratio target is <=1.03. Both scenarios use the same exact model and full-metrics equivalence checks; early overlapping exploratory timings are not used for the final ratio.\n\n')
for scenario in ('M_direct','M_memory'):
    groups=defaultdict(list)
    for r in rows:
        if r['config_name']==scenario and r['engine']=='parallel' and r['threads']>1:groups[(r['store'],r['sched'],r['threads'])].append(r)
    matrix=[]
    for store in ('orderfree','central','sharded','globallock'):
        for sched in ('static-geo','static-sa','static-oracle','dynamic'):
            candidates=[(key,group[-2:]) for key,group in groups.items() if key[:2]==(store,sched)]
            assert len(candidates)==1,(scenario,store,sched)
            (key,group),=candidates;assert len(group)==2
            phase=[statistics.mean(r['phase_s'][p] for r in group) for p in ('event','lock','barrier','drain','observe','sched')]
            matrix.append([store,sched,key[2],f'{mean(group,"wall_s"):.6f}',*[f'{v:.6f}' for v in phase]])
    out.append(f'### {scenario}\n\n')
    out.append(table(['Store','Scheduler','Workers','Wall s','Event','Lock/wait','Barrier','Drain','Observe','Sched'],matrix))
    out.append('\n')
padding=[r for r in read('p6_padding.jsonl') if r['engine']=='parallel']
by_header=defaultdict(list)
for r in padding:by_header[r['extra']['queue_header_bytes']].append(r)
if by_header:
    out.append('### Queue layout and instrumentation\n\nM_direct uses the full 60 s horizon, seed 1, six pinned physical workers, two rounds per build.\n\n')
    out.append(table(['Queue header bytes','Run 1 s','Run 2 s','Mean s'],[[size,*[f'{r["wall_s"]:.6f}' for r in g[-2:]],f'{mean(g[-2:],"wall_s"):.6f}'] for size,g in sorted(by_header.items())]))
    no=[r for r in read('p6_instrumentation.jsonl') if r['engine']=='parallel'][-2:]
    instrumented=by_header[64][-2:]
    if no:
        overhead=100*(mean(instrumented,'wall_s')/mean(no,'wall_s')-1)
        out.append(f'\nInstrumentation on: {mean(instrumented,"wall_s"):.6f} s; off: {mean(no,"wall_s"):.6f} s; measured overhead {overhead:.3f}%. The acceptance limit is <3%. A negative measured overhead reflects timing noise; no speedup from instrumentation is claimed.\n')
for name,label in [('p6_memory_profile_new.json','radix queue'),('p6_memory_profile_oldqueue.json','old queue with optimized model')]:
    p=ROOT/'results'/name
    if p.exists():
        d=json.loads(p.read_text());out.append(f'\nSampled M_memory profile ({label}, .5 s prefix): wall {d["wall_s"]:.6f} s; heap pop/maintenance {d["heap_pop_s"]:.6f} s; heap push {d["heap_push_s"]:.6f} s; store create/apply/BSM {d["store_create_s"]:.6f}/{d["store_apply_s"]:.6f}/{d["store_bsm_s"]:.6f} s. These are diagnostic sampled inclusive times and must not be added to handler times.\n')
        out.append(table(['Handler','Events','Sampled inclusive seconds'],[[k,v['events'],f'{v["inclusive_s"]:.6f}'] for k,v in d['handlers'].items()]))
check=Path('/tmp/p6-check.log')
if check.exists():out.append('\n### Final gate\n\n```text\n'+check.read_text()+'```\n')
# One line per changed file, including newly added evidence.
paths=subprocess.check_output(['git','diff','--name-only'],cwd=ROOT,text=True).splitlines()
paths+=subprocess.check_output(['git','ls-files','--others','--exclude-standard'],cwd=ROOT,text=True).splitlines()
out.append('\n## File list\n\n'+''.join('- `'+p+'`\n' for p in sorted(set(paths))))
p=ROOT/'docs/P6_REPORT.md';text=p.read_text().split('\n\n## Measured results')[0]
p.write_text(text+''.join(out))
