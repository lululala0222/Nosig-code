#!/usr/bin/env bash
# Two runs per layout/build, all saved through bench.sh.
set -euo pipefail
cd "$(dirname "$0")/.."
# Each command makes exactly two runs. Use the same optimized serial denominator.
scripts/bench.sh -t 60 -d 'P6 padded queue headers at six workers' -o results/p6_padding.jsonl M_direct 6
python3 - <<'PY'
import json
rows=[json.loads(l) for l in open('results/p6_padding.jsonl')]
with open('results/p6_reference/M_direct_60.jsonl','w') as out:
    for r in [r for r in rows if r['engine']=='serial'][-2:]:out.write(json.dumps(r)+'\n')
PY
scripts/bench.sh -b build-unpadded/nosig -R results/p6_reference/M_direct_60.jsonl -t 60 \
  -d 'P6 unpadded queue headers at six workers' -o results/p6_padding.jsonl M_direct 6
scripts/bench.sh -b build-noinstr/nosig -R results/p6_reference/M_direct_60.jsonl -t 60 \
  -d 'P6 instrumentation disabled at six workers' -o results/p6_instrumentation.jsonl M_direct 6
# Padded/instrumented parallel results above are the instrumentation-on reference.
