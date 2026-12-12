#!/usr/bin/env bash
# E16 (supplementary "What a snapshot misses"): C528 with the contact plan frozen at t=0
# versus the moving constellation, 60-600 s, one Serial run per configuration.
# It compares counts (station load, delivered pairs), not wall time, so any host works.
# Usage: scripts/run_e16.sh [OUT.jsonl]   (default results/raw/e16/$(hostname).jsonl)
# Result files are append-only; the contact summary goes to a new file and is never overwritten.
set -euo pipefail
cd "$(dirname "$0")/.."
out="${1:-results/raw/e16/$(hostname).jsonl}"
mkdir -p "$(dirname "$out")"
for cfg in configs/rebuttal/E16_M_*.json; do
  echo "== $cfg"
  ./build/nosig --config "$cfg" --engine serial --pilot --seed 1 --out "$out"
done
# Contact starts and ends of the moving C528 plan over 600 s.
contacts="$(dirname "$out")/contacts_M_600s_$(hostname).txt"
if [[ ! -e "$contacts" ]]; then
  ./build/nosig-contacts --config configs/rebuttal/E16_M_direct_dynamic_600s.json --seed 1 >> "$contacts"
fi
echo "appended to $out"
# The C1584 topology summary of the horizon table (results/raw/e18/contacts_L_{15,60,600}s.txt) is
#   ./build/nosig-contacts --config configs/rebuttal/L_direct_600s.json --seed 1 --sim-time T
# for T in 15, 60 and 600.
