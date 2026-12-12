#!/usr/bin/env bash
# Two-run development matrix; all simulator runs and builds share the lab benchmark lock.
set -euo pipefail
cd "$(dirname "$0")/.."
args=()
if [ "${1:-}" = -t ]; then
  [ $# -ge 2 ] || { echo "missing simulation time" >&2; exit 2; }
  args=(-t "$2"); shift 2
fi
[ $# -ge 2 ] || { echo "usage: $0 [-t sim_time] <scenario> <threads...>" >&2; exit 2; }
scenario="$1"; shift
name="$(basename "$scenario" .json)"
output="results/perf_matrix_${name}_$(date +%Y%m%dT%H%M%S)_$$.jsonl"
flock /tmp/nosig-bench.lock scripts/bench.sh "${args[@]}" \
  -d 'Measure parallel orderfree dynamic scaling with a serial reference.' \
  -o "$output" "$scenario" "$@"
python3 scripts/phase_table.py "$output"
echo "Complete result lines: $output"
