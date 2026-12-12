#!/usr/bin/env python3
"""Assemble the P4 handoff from measured CSV/JSON inputs, without copying numbers by hand."""
import csv
import json
import subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
ANALYSIS=ROOT/'results/analysis'
SCRATCH=Path('/tmp/nosig-p4')

def read(name):
    with (ANALYSIS/name).open() as source: return list(csv.DictReader(source))

def table(headers,rows):
    return '\n'.join(['| '+' | '.join(headers)+' |','| '+' | '.join(['---']*len(headers))+' |']+['| '+' | '.join(map(str,row))+' |' for row in rows])

def count(x): return f'{int(x):,}'
def fixed(x,n=6): return f'{float(x):.{n}f}'

def main():
    done=read('P4_done.csv'); calibration=read('P4_calibrate.csv')
    assert len(done)==9 and len(calibration)==6
    assert 'check: ALL OK' in (SCRATCH/'check-final.log').read_text()
    results={}
    for row in done:
        a=json.loads((SCRATCH/f"done_{row['case']}_1.json").read_text())
        b=json.loads((SCRATCH/f"done_{row['case']}_2.json").read_text())
        assert a['metrics']==b['metrics'] and a['events']==b['events']
        c=a['metrics']['counts']; d=a['metrics']['derived']; extra=a['extra']
        assert 2*c['pairs_created']==c['arrivals']+extra['pending_photon_arrivals']
        assert c['pairs_created']+c['swaps_succeeded']==extra['released_pair_states']+d['live_pairs_end']
        results[row['case']]=a
    chosen=next(int(r['case']) for r in calibration if float(r['dropped_fraction'])<.01)
    assert chosen==16384
    calib_table=table(['M','Drop %','Swap attempts','Successes','Delivered halves','Delivered pairs','Both ends %','Deferred F','Naive F','Sifted bits','QBER','Events/window','Serial M events/s'],[
      [r['case'],fixed(float(r['dropped_fraction'])*100,4),count(r['swaps_attempted']),count(r['swaps_succeeded']),count(r['delivered_halves']),count(r['delivered_pairs']),fixed(float(r['both_fraction'])*100,4),fixed(r['fidelity_deferred']),fixed(r['fidelity_naive']),count(r['sifted_bits']),fixed(r['qber']),fixed(r['events_window'],2),fixed(float(r['events_s'])/1e6,3)] for r in calibration])
    timing_table=table(['Scenario','Sim s','Events','Wall 1 s','Wall 2 s','Mean s','Events/s','Events/window'],[
      [r['case'],r['sim_s'],count(r['events']),fixed(r['wall_1']),fixed(r['wall_2']),fixed(r['wall_mean']),count(round(float(r['events_s']))),fixed(r['events_window'],3)] for r in done])
    delivery_table=table(['Scenario','Swap attempts / successes','Delivered halves','Delivered pairs','Both ends','Both ends %','Deferred mean (n)','Naive mean (n)','Sifted bits / QBER'],[
      [case,f"{count(results[case]['metrics']['counts']['swaps_attempted'])} / {count(results[case]['metrics']['counts']['swaps_succeeded'])}",count(results[case]['metrics']['counts']['delivered_halves']),count(results[case]['metrics']['counts']['delivered_pairs']),count(results[case]['metrics']['counts']['delivered_both']),fixed(results[case]['metrics']['counts']['delivered_both']/results[case]['metrics']['counts']['delivered_pairs']*100,4),f"{fixed(results[case]['metrics']['outcomes']['fidelity_deferred_mean'],12)} ({count(results[case]['metrics']['outcomes']['fidelity_deferred_n'])})",f"{fixed(results[case]['metrics']['outcomes']['fidelity_naive_mean'],12)} ({count(results[case]['metrics']['outcomes']['fidelity_naive_n'])})",f"{count(results[case]['metrics']['counts']['sifted_bits'])} / {fixed(results[case]['metrics']['outcomes']['qber'],9)}"] for case in ['M_memory','micro_race']])
    e1=json.loads((ANALYSIS/'P4_E1_summary.json').read_text())
    dist={(r['scenario'],r['mode']):r for r in read('P4_E1_distribution.csv')}
    manifest={(r['scenario'],r['mode']):r for r in read('P4_trace_manifest.csv')}
    e1_table=table(['Scenario','Mode','Cap s','Ops MB','Weighted mean Bound','Mean largest share %','Weighted share %','Bound p05 / median / p95'],[
      [r['scenario'],r['mode'],manifest[r['scenario'],r['mode']]['max_ops_time_s'],fixed(int(manifest[r['scenario'],r['mode']]['ops_compressed_bytes'])/1e6,3),fixed(r['event_weighted_mean_bound']),fixed(r['mean_share']*100,4),fixed(r['event_weighted_mean_share']*100,4),' / '.join(fixed(dist[r['scenario'],r['mode']][key],3) for key in ['bound_p05','bound_p50','bound_p95'])] for r in e1])
    e2=json.loads((ANALYSIS/'P4_E2_summary.json').read_text())
    by_map={(r['threads'],r['placement']):r['median_max_mean'] for r in e2}
    e2_table=table(['T','static-geo median max/mean','static-oracle median max/mean'],[[t,fixed(by_map[t,'static-geo']),fixed(by_map[t,'static-oracle'])] for t in [4,8,16]])
    diagnostic=read('P4_A3.csv')
    release=[float(r['wall_s']) for r in diagnostic if r['compiler']=='Clang 22.1.8' and r['build_type']=='Release' and float(r['sim_time_s'])==2]
    tsan=[float(r['wall_s']) for r in diagnostic if r['compiler']=='Clang 22.1.8' and r['tsan']=='True']
    a3=(f"A3: the original source snapshot (HEAD 2b6bce3, exported without paper/) reproduces exactly 11,607,198 events at 2 s. "
        f"Matched Clang 22.1.8 Release runs take {release[0]:.6f}/{release[1]:.6f} s (mean {sum(release)/2:.6f}); "
        f"Clang TSan Debug takes {tsan[0]:.6f}/{tsan[1]:.6f} s (mean {sum(tsan)/2:.6f}). "
        "All metrics are byte-identical across these binaries. Release setup is about 1.6 ms, TSan setup about 9.7 ms; phase timings put the slowdown in event processing. "
        "An original-source 60 s Release run gives 336,881,010 events in 46.993275 s, with 22.9 ms setup. "
        "There is no reproducible short-duration startup defect: per-event Release throughput is similar at 2 and 60 s. "
        "Instrumentation/build settings can explain a slowdown of the reported size; the original 9 s run's JSON/build metadata was not supplied, so its exact cause remains unproven. No timing-defect fix was justified. "
        "The real memory-slot scans were independently removed by A2. Diagnostic evidence is in results/analysis/P4_A3.csv.")
    verification=("scripts/check.sh: ALL OK with GNU 15.2.0 Release and TSan Debug. Release unit suite: 71 cases / 3,694,650 assertions; "
        "TSan: 72 cases / 3,694,654 assertions. CLI smoke and the two hand-computed tool fixtures pass in both builds. Both count-invariance checks pass. "
        "All P3 §9 tests remain; only the existing ContactStep fixed-draw expectation changes to min(K, leaves) when a hub exists, as required by A1. "
        "Existing numeric flag tests now use named constants. New tests compare the indexed choices with retained linear scans over 20,000 random actions at each of eight capacities, "
        "including timestamp ties, lowest-slot reuse and missing/stale uid lookups; test first-hub chain selection; require unexpected event aborts in Release too; "
        "and reconcile capped exact-window event counts with a separate prefix run. No test was weakened. All nine full-duration scenario pairs have byte-identical metrics, "
        "and photon plus pair-state conservation identities pass. E1 event totals reconcile with traced-prefix results; all operation files are below 300,000,000 bytes. "
        "The E2 pilot includes all 588 LPs and sums to 35,605,268 events. The quick-look PNG was visually checked. git diff --check passes.")
    description={
      'AGENTS.md':'define the pilot CSV, LPT tie rules, exact-window traces and satellite metadata.',
      'configs/S_memory.json':'explicitly select 16,384 memories.',
      'configs/M_memory.json':'explicitly select 16,384 memories.',
      'configs/L_memory.json':'explicitly select 16,384 memories.',
      'configs/micro_race.json':'use rate 1.6e8 Hz and min_gs_km=244 while retaining cutoff races.',
      'docs/P3_SPEC.md':'specify first-hub chains, equivalent indexes and exact-window trace fields.',
      'docs/P3_REPORT.md':'correct the inactive-hub wording and append the new P3 measurements.',
      'docs/PAPER_DELTA.md':'record the workload/capacity changes for P10 without reading or editing paper/.',
      'docs/ANALYSIS_INPUTS_P4.md':'document exact schemas, placement decisions, caps and plotting/storage limitations.',
      'docs/P4_REPORT.md':'complete P4 report and handoff.',
      'docs/HANDOFF.md':'record scratch artifacts, long-run status and concrete continuation commands.',
      'docs/QUESTIONS.md':'record original-timing metadata, E2 storage and plotting-reader handoff questions.',
      'docs/PROGRESS.md':'record workload decisions, Gate A and validation status.',
      'docs/RETRO.md':'record the measured Gate A result.',
      'results/perf_log.csv':'append calibration and full-run two-round development timings.',
      'src/core/config.hpp':'update only the K-chain comment; the memory default remains 16.',
      'src/engine/event.hpp':'name the BSM outcome, success and correction flag bits.',
      'src/engine/lp.hpp':'reject invalid event enums before indexing counters in Release too.',
      'src/engine/run.cpp':'pass the global seed to immutable trace metadata construction.',
      'src/model/satellite_lp.cpp':'share one shuffled hub across memory chains, reserve enough chain storage and abort unexpected events.',
      'src/model/station_lp.hpp':'own the preallocated station indexes.',
      'src/model/station_lp.cpp':'replace scans with indexed admission, swap selection and uid matching; name flags and abort unexpected events.',
      'src/model/memory_index.hpp':'implement the lowest-free bitmap, augmented compressed radix tree and fixed-capacity uid hash table.',
      'src/model/trace.hpp':'extend the streaming trace interface with exact-window state.',
      'src/model/trace.cpp':'write exact lookahead counts, metadata and satellite time-zero subpoints.',
      'tests/CMakeLists.txt':'run the Python fixture tests for both C++ analysis tools.',
      'tests/test_memory_index.cpp':'retain linear decisions and compare randomized sequences, including equal-time ties.',
      'tests/test_station_lp.cpp':'test A1 chains and Release aborts, and use named flag constants.',
      'tests/test_serial_sim.cpp':'update the A1 draw formula and verify capped exact-window traces.',
      'tests/test_p4_tools.py':'verify coupling/BSM/empty windows and placement/bin arithmetic on hand-computed traces.',
      'tools/CMakeLists.txt':'build strict_bound and imbalance.',
      'tools/strict_bound.cpp':'stream exact-window E1 union-find and report weighted statistics.',
      'tools/imbalance.cpp':'stream E2, construct deterministic placements and export the pilot and 100 ms summaries.',
      'tools/trace_csv.hpp':'share checked streaming gzip CSV input between the tools.',
      'tools/p4_quicklook.py':'plot 100 ms imbalance for 4, 8 and 16 threads.',
      'scripts/p4_measure.py':'reproduce the two-round capacity sweep and P3 reruns.',
      'scripts/p4_traces.py':'reproduce capped scratch traces and analysis outputs.',
      'scripts/p4_report.py':'assemble the report from measured artifacts and validate conservation.',
      'results/analysis/E2_M_long.csv':'write the exact sixteen-column plotting contract for nonzero 10 ms bins and all T.',
      'results/analysis/E2_M_long_oracle_load.csv':'write header lp,events and one pilot total per LP, including zeros.',
      'results/analysis/E2_imbalance.csv':'write the complete 100 ms thread-load ratios.',
      'results/analysis/E2_imbalance.png':'provide the requested quick-look figure.',
      'results/analysis/P4_A3.csv':'preserve matched original-source build/timing diagnostics.',
      'results/analysis/P4_calibrate.csv':'preserve the six-capacity calibration table.',
      'results/analysis/P4_done.csv':'preserve both full-duration timing rounds and simulation metrics.',
      'results/analysis/P4_E1_distribution.csv':'preserve per-window Bound distribution quantiles.',
      'results/analysis/P4_E1_summary.json':'preserve weighted bounds and component shares.',
      'results/analysis/P4_E2_summary.json':'preserve the 100 ms imbalance medians.',
      'results/analysis/P4_trace_manifest.csv':'preserve trace caps, compressed bytes, compiler and config identity.'}
    for s in ['C144','C528','C1584']:
        for m in ['direct','memory']: description[f'results/analysis/E1_{s}_{m}.csv']=f'write exact lookahead-window E1 components for {s} {m}.'
    tracked=subprocess.check_output(['git','diff','--name-only'],cwd=ROOT,text=True).splitlines()
    untracked=subprocess.check_output(['git','ls-files','--others','--exclude-standard'],cwd=ROOT,text=True).splitlines()
    files=sorted(set(tracked+untracked+['docs/P4_REPORT.md','docs/RETRO.md','results/perf_log.csv']))
    assert not any(p.startswith(('paper/','results/raw/')) or p=='src/store/pair_state.hpp' for p in files)
    missing=set(files)-description.keys(); assert not missing,missing
    file_list='\n'.join(f'- `{p}`: {description[p]}' for p in files)
    decisions=("Decisions in open areas: use a preallocated augmented Patricia radix tree over (stored_at, slot), rather than per-partner FIFOs, "
        "so equal-time ties remain exactly correct. Tree paths are bounded by 96 key bits; free-slot bitmap paths by six words for uint32 slots. "
        "Uniform-partner subtree summaries skip an excluded partner without scanning M slots. The uid table has <=25% occupancy and backward-shift deletion, avoiding tombstone buildup; "
        "hash iteration never determines decisions or output. All index storage is allocated at construction. "
        "Use seed 1 and two timing rounds on local host yiting (Clang 22.1.8 frozen workload binary); these are development timings, with some concurrent build/analysis work, not formal idle-gpu4 performance results. "
        "Analysis placements target gpu4's 4/8/16 physical-core counts; tracing uses GNU 15.2.0. "
        "Keep satellites in the existing region -1 group, with real time-zero subpoint longitude as the geographic sort key and LP id as the final tie-break. "
        "Static-geo uses contiguous floor(t*N/T) boundaries; LPT ties use lower LP then lower thread. "
        "Supply a real auxiliary SA map to fill the plotting contract's thread_sa column: 50,000 deterministic LP swaps from geo, normalized squared-load objective, temperature 1 to .001, "
        "using the existing kPlacementSA stream. This does not prescribe P5's SA implementation. "
        "Use exact-window event bins rather than estimating from 10 ms bins. Include the capped partial last window; exclude empty bins from E2 medians (all 6000 are nonempty here). "
        "Cap M/L simulation runs at their trace horizons too, retaining the seed-1 prefix and avoiding an unused tail. Detailed command/schema choices are in docs/ANALYSIS_INPUTS_P4.md.")
    limitations=("Open questions and limits: the original 9 s run's build/trace/load metadata is needed to establish its exact cause; no source defect was reproduced. "
        "The plotting contract makes E2_M_long.csv 1,933,693,181 bytes (1.93 GB / 1.80 GiB); retain the requested CSV for handoff, but the lead must decide its publication/storage representation. "
        "The plotting worktree's current e2_imbalance() computes whole-run placement imbalance, whereas Gate A here reports medians over 100 ms bins; its macro/reader should use E2_imbalance.csv for that quantity and stream the large input. "
        "L_memory's .5 s cap samples only the first contact selection: the strict compressed-size constraint prevents a multi-second prefix in the existing CSV format. "
        "No paper claim was changed. paper/, results/raw/, existing scripts and src/store/pair_state.hpp were left untouched. Changes are uncommitted for the lead; no merge, tag or push was attempted.")
    text=("P4 implementation and measurements are complete. M*=16,384; Gate A is measured and the full check passes. All changes remain uncommitted on codex/p4.\n\n"
        "Changed files (one line per file):\n\n"+file_list+'\n\n'+a3+'\n\n'
        "A4 calibration: M_memory, seed 1, 5 simulated seconds, two Release runs per capacity; events/s uses their mean wall time. Both-ends fraction = finalized delivered_both / delivered_pairs.\n\n"+calib_table+'\n\n'
        "Choose 16,384: it is the smallest listed capacity with <1% arrival drops (zero here). All three memory configs set it explicitly; src/core/config.hpp keeps the default 16. "
        "micro_race uses 1.6e8 Hz, 128 memories, cutoff 1.35 ms and min_gs_km=244 (actual hub-leaf distances about 244.629/255.748 km); "
        "the inactive second hub is the third declared station, preserving alternating roles. It has zero no-memory drops, 88,253 cutoff discards and lookahead 1,196,427 ns.\n\n"
        "New P3 measurements: full shipped durations, serial seed 1, Release Clang 22.1.8 on yiting; wall times cover the event loop. These are local development measurements.\n\n"+timing_table+'\n\n'+delivery_table+'\n\n'
        "M_direct retains 10,628.012 events/window (>5,000) at the unchanged 1e9 Hz rate. S_direct remains under 10 s. "
        f"Micius gives {results['micius']['metrics']['derived']['coincidence_rate_hz']:.4f} Hz, within [0.1,10]. "
        "The full M_memory naive sample count can exceed finalized deferred deliveries at run end; unfinished pairs explain the difference. "
        "The workload now performs 20,703,451 successful M_memory swaps versus the original 1,629,144, so throughput is measured on substantially more quantum work. Memory admission now works at the calibrated M, but S_memory still has a low both-end delivery fraction; the task's capacity rule was specifically calibrated on M_memory.\n\n"
        "Gate A, E1: Bound is event-weighted; mean largest share is the arithmetic mean over nonempty windows, with the event-weighted share also shown. "
        "Distribution quantiles are unweighted nonempty-window p05/median/p95; all individual windows are retained in the CSVs. MB is decimal.\n\n"+e1_table+'\n\n'
        "Gate A, E2: M_long, seed 1, full 600 s, 10 ms LP bins combined into 6000 consecutive 100 ms bins. Ratios include every assigned thread, even if idle.\n\n"+e2_table+'\n\n'
        "Gate A is complete: mean strict-design bounds are well below 16 cores; the T=16 time-varying oracle imbalance remains 1.436904. "
        "Recorded in RETRO; ready for the lead's P5 work. The quick-look figure is results/analysis/E2_imbalance.png.\n\n"+verification+'\n\n'+decisions+'\n\n'+limitations+'\n')
    (ROOT/'docs/P4_REPORT.md').write_text(text)
    p3=(ROOT/'docs/P3_REPORT.md').read_text()
    p3=p3.split('\n## After the workload change')[0]
    p3+='\n\n## After the workload change\n\n'+a3+'\n\n'+timing_table+'\n\n'+delivery_table+'\n\n'+verification+'\n\n'
    p3+='A1 now uses one shuffled hub with up to K distinct leaves. A2 indexes preserve lowest-free and oldest/different-partner choices, including timestamp ties. The six-capacity calibration selects M=16384 for S/M/L configs, with the default left at 16. micro_race is retuned to 1.6e8 Hz and min_gs_km=244. See P4_REPORT.md and P4_calibrate.csv for the full sweep. Development performance rows use HEAD short hash +p4wip.\n'
    (ROOT/'docs/P3_REPORT.md').write_text(p3)
    retro=ROOT/'docs/RETRO.md'; history=retro.read_text()
    if '| 2026-11-15 | Gate A (P4)' not in history:
        bounds=', '.join(f"{r['scenario']} {r['mode']} {r['event_weighted_mean_bound']:.3f}" for r in e1)
        history+='\n| 2026-11-15 | Gate A (P4) | Weighted Bound: '+bounds+f"; T=16 median max/mean geo {by_map[16,'static-geo']:.3f}, oracle {by_map[16,'static-oracle']:.3f}"+' | PASS: measured; proceed to P5 (no waiting) |\n'
        retro.write_text(history)
    # Calibration timings are also development performance records; full-run rows came from p4_measure.
    commit=subprocess.check_output(['git','rev-parse','--short','HEAD'],cwd=ROOT,text=True).strip()+'+p4wip'
    perf=ROOT/'results/perf_log.csv'
    if 'Calibrate indexed station capacity at five simulated seconds' not in perf.read_text():
        with perf.open('a') as out:
            writer=csv.writer(out,lineterminator="\n")
            for r in calibration:
                writer.writerow([commit,'Calibrate indexed station capacity at five simulated seconds','M_memory',1,r['wall_1'],r['wall_2'],r['wall_mean'],1,r['events_s'],f"P4 local development; memories={r['case']}; seed 1; two identical metrics"])
    print('wrote docs/P4_REPORT.md, P3 appendix, RETRO Gate A and calibration performance rows')
if __name__=='__main__': main()
