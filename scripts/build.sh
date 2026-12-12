#!/usr/bin/env bash
# Configure and build one build tree, picking a toolchain that exists on this machine.
#   scripts/build.sh release   -> build/        (-O3 -march=native -DNDEBUG)
#   scripts/build.sh tsan      -> build-tsan/   (Debug + ThreadSanitizer)
#   scripts/build.sh debug     -> build-debug/  (Debug, asserts on)
#   scripts/build.sh noinstr|unpadded|profile -> separate development comparison trees
# Compiler: $CXX if set; else g++ (>= 11) or clang++; else zig c++ via scripts/toolchain/.
# Output is quiet on success; on failure the last lines of the log are printed.
set -euo pipefail
cd "$(dirname "$0")/.."
kind="${1:-release}"
case "$kind" in
  release) dir=build;       args=(-DCMAKE_BUILD_TYPE=Release -DNOSIG_TEST_HOOKS=ON) ;;
  tsan)    dir=build-tsan;  args=(-DCMAKE_BUILD_TYPE=Debug -DNOSIG_TSAN=ON -DNOSIG_TEST_HOOKS=ON) ;;
  profile) dir=build-profile; args=(-DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_FLAGS=-pg -DCMAKE_EXE_LINKER_FLAGS=-pg -DNOSIG_PROFILE_STATIONS=ON) ;;
  noinstr) dir=build-noinstr; args=(-DCMAKE_BUILD_TYPE=Release -DNOSIG_NO_INSTR=ON) ;;
  unpadded) dir=build-unpadded; args=(-DCMAKE_BUILD_TYPE=Release -DNOSIG_PAD_QUEUES=OFF) ;;
  debug)   dir=build-debug; args=(-DCMAKE_BUILD_TYPE=Debug) ;;
  *) echo "usage: $0 [release|tsan|debug|noinstr|unpadded|profile]" >&2; exit 2 ;;
esac

export PATH="$HOME/.local/bin:$HOME/.nosig-tools/bin:$PATH"
if [ -z "${CXX:-}" ]; then
  if command -v g++ >/dev/null && [ "$(g++ -dumpversion | cut -d. -f1)" -ge 11 ]; then
    CXX=g++
  elif command -v clang++ >/dev/null; then
    CXX=clang++
  elif command -v python-zig >/dev/null; then
    CXX="$PWD/scripts/toolchain/zig-c++"
    args+=(-DCMAKE_AR="$PWD/scripts/toolchain/zig-ar" -DCMAKE_RANLIB="$PWD/scripts/toolchain/zig-ranlib")
  else
    echo "no C++20 compiler found (need g++ >= 11, clang++, or 'uv tool install ziglang')" >&2
    exit 1
  fi
fi
if command -v ninja >/dev/null; then args+=(-G Ninja); fi

# A build tree configured with another compiler must be recreated: CMake would otherwise
# delete its cache and re-run WITHOUT the -D options above (silently dropping NOSIG_TSAN).
if [ -f "$dir/CMakeCache.txt" ]; then
  cached="$(sed -n 's/^CMAKE_CXX_COMPILER:[A-Z]*=//p' "$dir/CMakeCache.txt")"
  if [ "$cached" != "$CXX" ] && [ "$cached" != "$(command -v "$CXX" 2>/dev/null)" ]; then
    echo "compiler changed ($cached -> $CXX): recreating $dir"
    rm -rf "$dir"
  fi
fi

log="$(mktemp)"
trap 'rm -f "$log"' EXIT
if ! { cmake -S . -B "$dir" -DCMAKE_CXX_COMPILER="$CXX" "${args[@]}" \
       && cmake --build "$dir" -j "${NOSIG_BUILD_JOBS:-$(nproc)}"; } >"$log" 2>&1; then
  tail -n 60 "$log" >&2
  echo "build ($kind) FAILED" >&2
  exit 1
fi
grep -E "warning:" "$log" | sort -u | head -n 20 || true
# The tree must really be what was asked for.
want_tsan=OFF; want_type=Release
case "$kind" in tsan) want_tsan=ON; want_type=Debug ;; debug) want_type=Debug ;; esac
got_tsan="$(sed -n 's/^NOSIG_TSAN:BOOL=//p' "$dir/CMakeCache.txt")"
got_type="$(sed -n 's/^CMAKE_BUILD_TYPE:[A-Z]*=//p' "$dir/CMakeCache.txt")"
if [ "$got_tsan" != "$want_tsan" ] || [ "$got_type" != "$want_type" ]; then
  echo "build ($kind) FAILED: $dir is configured with NOSIG_TSAN=$got_tsan, CMAKE_BUILD_TYPE=$got_type" >&2
  exit 1
fi
echo "build ($kind) ok: $dir  [$CXX]"
