#!/usr/bin/env bash
# E17 on gpu4 after the main rebuttal queue exits (setup_sequence refused the old non-git copy).
export PATH="$HOME/.local/bin:$HOME/.nosig-tools/bin:$PATH"
export UCX_TLS=self,sm
cd "$HOME/nosig"
until grep -q "^\[exit" logs/reb_gpu4.log; do sleep 60; done
{
mkdir -p "$HOME/nosig-old-psq"
for d in SeQUeNCe-Parallel sequence-venv; do
  if [ -e "third_party/$d" ] && [ ! -d "third_party/$d/.git" ] && [ "$d" = SeQUeNCe-Parallel ]; then mv "third_party/$d" "$HOME/nosig-old-psq/$d"; fi
  if [ "$d" = sequence-venv ] && [ -e "third_party/$d" ] && [ ! -x "third_party/$d/bin/mpiexec" ]; then mv "third_party/$d" "$HOME/nosig-old-psq/$d"; fi
done
OUT=results/raw/e17
mkdir -p "$OUT" /tmp/yiting-e17
scripts/setup_sequence.sh || { echo "FAILED setup_sequence"; exit 1; }
scripts/run_psq_vs_nosig.sh --host-cores 16 --reps 3 --horizon 1.25 --seed 1 --scenarios S_direct \
  --campaign e17-direct-gpu4 --timeout 14400 --resume --work-dir /tmp/yiting-e17 \
  --dynamic-out "$OUT/gpu4-direct-dynamic.jsonl" --sequence-out "$OUT/gpu4-direct-sequence.jsonl" --frozen-out "$OUT/gpu4-direct-frozen.jsonl" || echo "FAILED E17 direct"
scripts/run_psq_vs_nosig.sh --host-cores 16 --reps 1 --horizon 0.25 --seed 1 --scenarios S_memory \
  --campaign e17-memory-gpu4 --timeout 14400 --resume --work-dir /tmp/yiting-e17 \
  --dynamic-out "$OUT/gpu4-memory-dynamic.jsonl" --sequence-out "$OUT/gpu4-memory-sequence.jsonl" --frozen-out "$OUT/gpu4-memory-frozen.jsonl" || echo "FAILED E17 memory"
} > logs/e17_gpu4.log 2>&1
echo "[exit $?] $(date)" >> logs/e17_gpu4.log
