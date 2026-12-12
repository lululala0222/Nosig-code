#!/usr/bin/env bash
# The gate before any merge: Release + TSan builds, ctest in both, count invariance.
# Prints only failures and one summary line per step.
#   scripts/check.sh            full check
#   scripts/check.sh --quick    Release build + ctest only (while iterating)
#   scripts/check.sh --long     extended pre-experiment gate (same tests plus broad matrices)
set -uo pipefail
cd "$(dirname "$0")/.."
export PATH="$HOME/.local/bin:$HOME/.nosig-tools/bin:$PATH"
quick=0
long=0
case "${1:-}" in
  --quick) quick=1 ;;
  --long) long=1 ;;
  "") ;;
  *) echo "usage: $0 [--quick|--long]" >&2; exit 2 ;;
esac
fail=0
gate_start=$SECONDS

step() {  # step <name> <command...>: run quietly, show the tail on failure
  local name="$1"; shift
  local log
  if [ "$long" = 1 ]; then
    mkdir -p "${NOSIG_CHECK_LOG_DIR:-/tmp/nosig-check-long}"
    log="${NOSIG_CHECK_LOG_DIR:-/tmp/nosig-check-long}/${name//[^a-zA-Z0-9]/_}.log"
  else
    log="$(mktemp)"
  fi
  local t0=$SECONDS
  if "$@" >"$log" 2>&1; then
    echo "ok    $name ($((SECONDS - t0))s)"
  else
    echo "FAIL  $name ($((SECONDS - t0))s)"
    tail -n 60 "$log"
    fail=1
  fi
  if [ "$long" = 0 ]; then rm -f "$log"; fi
}

step "build release" scripts/build.sh release
step "ctest release" ctest --test-dir build --output-on-failure
step "P5 script tests" python3 tests/test_p5_scripts.py
step "P6 script tests" python3 tests/test_p6_scripts.py
step "E1/E2 trace lifecycle tests" python3 tests/test_e1fix_scripts.py
step "phase table tests" python3 tests/test_perf_scripts.py
step "analysis tests (generated configs, table widths)" make -s test-analysis
if [ "$quick" = 0 ]; then
  step "build tsan" scripts/build.sh tsan
  # Guard against a "tsan" tree that is not instrumented (it happened after a compiler change).
  step "tsan symbols are linked" bash -c 'nm build-tsan/nosig | grep -q "__tsan_init"'
  # Older TSan runtimes (GCC 13) abort with "unexpected memory mapping" under the kernel's
  # high-entropy ASLR; setarch -R turns ASLR off for the child processes (no root needed).
  tsan=()
  if command -v setarch >/dev/null; then tsan=(setarch "$(uname -m)" -R); fi
  step "tsan binary is instrumented" "${tsan[@]}" bash -c 'build-tsan/nosig --config configs/S_direct.json --sim-time 0.01 | python3 -c "import json,sys; d=json.load(sys.stdin); sys.exit(0 if d[\"tsan\"] and d[\"build_type\"]==\"Debug\" else 1)"'
  export TSAN_OPTIONS="halt_on_error=1 second_deadlock_stack=1 ${TSAN_OPTIONS:-}"
  step "ctest tsan" "${tsan[@]}" ctest --test-dir build-tsan --output-on-failure
  if [ "$long" = 1 ]; then
    # count_invariance defaults: S/M x direct/memory, seeds 1..5,
    # threads {1,2,8,available physical cores}, every store x scheduler.
    # These counts intentionally allow oversubscription via --no-pin.
    step "count invariance (release, long)" python3 scripts/count_invariance.py --binary build/nosig --sim-time .2 --progress
    step "statistical equivalence (pinned, long)" python3 scripts/stat_equivalence.py --sim-time .2 --pin --output /tmp/nosig-check-stat-long.json
    # Keep every store/scheduler and both observation modes under TSan. A .06 s
    # horizon crosses the 50 ms memory cutoff; one seed and 1/8 unpinned workers
    # bound this sanitizer-only step on development machines. Release/CI coverage
    # above retains the complete .2 s, five-seed, four-worker-count matrix.
    step "count invariance (tsan, long)" "${tsan[@]}" python3 scripts/count_invariance.py \
         --binary build-tsan/nosig --sim-time .06 --seeds 1 --threads 1 8 \
         --configs configs/S_direct.json configs/S_memory.json configs/M_direct.json configs/M_memory.json configs/micro_race.json \
         --obs deferred naive --progress
  else
    step "count invariance (release)" python3 scripts/count_invariance.py --binary build/nosig --sim-time .03 --seeds 1 2 --threads 1 8
    step "statistical equivalence" python3 scripts/stat_equivalence.py --sim-time .01 --output /tmp/nosig-check-stat.json
    step "count invariance (tsan)" "${tsan[@]}" python3 scripts/count_invariance.py \
         --binary build-tsan/nosig --sim-time .03 --seeds 1 --threads 8 --scheds dynamic dynamic-claim static-geo static-sa static-oracle \
         --stores orderfree central sharded globallock --configs configs/S_memory.json configs/micro_race.json --obs deferred naive
  fi
fi
echo "check: wall time $((SECONDS - gate_start))s"
if [ "$fail" = 0 ]; then echo "check: ALL OK"; else echo "check: FAILED"; fi
exit "$fail"
