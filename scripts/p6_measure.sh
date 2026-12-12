#!/usr/bin/env bash
# Sequential local development campaign. All CSV rows go through bench.sh; never raw/.
set -euo pipefail
cd "$(dirname "$0")/.."
output=results/p6_measurements.jsonl
mkdir -p results/p6_reference
for scenario in M_direct M_memory; do
  # Optimized serial reference and parallel one-worker baseline, two rounds each.
  scripts/bench.sh -t 2 -d 'P6 final serial and parallel one worker' -o "$output" "$scenario" 1
  python3 - "$output" "$scenario" <<'PY'
import json,sys
rows=[json.loads(l) for l in open(sys.argv[1])]
rows=[r for r in rows if r['config_name']==sys.argv[2] and r['engine']=='serial'][-2:]
with open('results/p6_reference/'+sys.argv[2]+'.jsonl','w') as out:
    for r in rows: out.write(json.dumps(r,sort_keys=True)+'\n')
PY
  scripts/bench.sh -b /tmp/nosig-p6-before -t 2 -d 'P6 frozen pre-change serial baseline' -o results/p6_old_baseline.jsonl "$scenario" 1
  scripts/bench.sh -l -t 2 -d 'P6 old global heap with optimized model and store clocks' -o results/p6_legacy_baseline.jsonl "$scenario"
  for store in orderfree central sharded globallock; do
    case "$store" in central) workers=5 ;; sharded) workers=2 ;; *) workers=6 ;; esac
    for sched in static-geo static-sa static-oracle dynamic; do
      echo "MEASURE $scenario $store $sched workers=$workers"
      scripts/bench.sh -t 2 -R "results/p6_reference/$scenario.jsonl" -s "$store" -p "$sched" \
        -d 'P6 store and scheduler phase comparison at physical core budget' -o "$output" "$scenario" "$workers"
    done
  done
done
# Full-horizon memory baseline validates Part A independently of the short matrix.
scripts/bench.sh -t 60 -d 'P6 full horizon optimized memory baseline' -o results/p6_full_memory.jsonl M_memory 1
scripts/bench.sh -b /tmp/nosig-p6-before -t 60 -d 'P6 full horizon frozen memory baseline' -o results/p6_full_old_memory.jsonl M_memory 1
