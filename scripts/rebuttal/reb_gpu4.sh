#!/usr/bin/env bash
# Rebuttal experiments rerun on gpu4 (same host as the paper) under the paper's strict idle limits. Order: short first, E19 last.
export PATH="$HOME/.local/bin:$HOME/.nosig-tools/bin:$PATH"
export UCX_TLS=self,sm
cd "$HOME/nosig"
{
for x in E12 E13 E11 E10 E15 E14 E18; do
  python3 -u scripts/exp.py --experiment $x --foreground || echo "FAILED $x"
done
OUT=results/raw/e17
mkdir -p "$OUT" /tmp/yiting-e17
if scripts/setup_sequence.sh; then
  scripts/run_psq_vs_nosig.sh --host-cores 16 --reps 3 --horizon 1.25 --seed 1 --scenarios S_direct \
    --campaign e17-direct-gpu4 --timeout 14400 --resume --work-dir /tmp/yiting-e17 \
    --dynamic-out "$OUT/gpu4-direct-dynamic.jsonl" --sequence-out "$OUT/gpu4-direct-sequence.jsonl" --frozen-out "$OUT/gpu4-direct-frozen.jsonl" || echo "FAILED E17 direct"
  scripts/run_psq_vs_nosig.sh --host-cores 16 --reps 1 --horizon 0.25 --seed 1 --scenarios S_memory \
    --campaign e17-memory-gpu4 --timeout 14400 --resume --work-dir /tmp/yiting-e17 \
    --dynamic-out "$OUT/gpu4-memory-dynamic.jsonl" --sequence-out "$OUT/gpu4-memory-sequence.jsonl" --frozen-out "$OUT/gpu4-memory-frozen.jsonl" || echo "FAILED E17 memory"
else
  echo "FAILED setup_sequence"
fi
python3 -u scripts/exp.py --experiment E19 --foreground || echo "FAILED E19"
} > logs/reb_gpu4.log 2>&1
echo "[exit $?] $(date)" >> logs/reb_gpu4.log
