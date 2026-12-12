#!/usr/bin/env bash
# Build the code-release archive from a committed revision (default HEAD).
#   scripts/make_release.sh [REV] [OUT.zip]
# Contents: simulator, tests, tools, configs, experiment and analysis scripts, all raw results,
# camera-ready LaTeX source. Left out: development notes and agent instructions, the
# anonymous submission and rebuttal sources, development performance logs, lab-server helpers,
# and an unrelated GPU micro-benchmark.
set -euo pipefail
cd "$(dirname "$0")/.."
rev="${1:-HEAD}"
out="${2:-$HOME/Downloads/nosig-code-release.zip}"
prefix="nosig/"
git archive --format=zip --prefix="$prefix" -o "$out" "$rev" -- \
  README.md AGENTS.md CMakeLists.txt Makefile pyproject.toml uv.lock experiments.yaml .gitignore \
  cmake src tests tools bench third_party configs scripts analysis camera_ready \
  results/raw results/analysis results/machine \
  docs/RESULT_SCHEMA.md docs/PSQ_SATELLITE.md docs/EXPERIMENTS.md \
  ':(exclude)tools/gpu_bench' \
  ':(exclude)scripts/servers.sh' ':(exclude)scripts/remote.sh' \
  ':(exclude)scripts/usage.sh' ':(exclude)scripts/usage_watch.sh' \
  ':(exclude)camera_ready/NOSIG-README.md'
echo "wrote $out ($(du -h "$out" | cut -f1), $(unzip -l "$out" | tail -1 | awk '{print $2}') files) from $(git rev-parse --short "$rev")"
