#!/usr/bin/env bash
# Development benchmark: build Release, run each point twice, append rows to results/perf_log.csv.
#   scripts/bench.sh [-d description] [-n notes] [-s store] [-p sched] [-t sim_time_s]
#                    [-c chunk] [-r resort_period] [-a sticky_slack] [-u] [-o result.jsonl] [-b binary] [-l] [-R reference.jsonl] <scenario> <threads...>
# -b selects an already-built binary; -l selects the test-only legacy heap.
# -R reuses exactly two serial reference rows, validating their config hash and counts.
# -u disables pinning. -o preserves both runs' complete result lines outside results/raw/.
# <scenario> is a config name (M_direct) or a path. The serial engine always runs first and is
# the speedup denominator; then the parallel engine runs at every listed thread count.
# This is the 2-run development protocol (AGENTS.md); final experiments use the P7 driver.
set -euo pipefail
cd "$(dirname "$0")/.."
desc="(no description)"; notes=""; store=orderfree; sched=dynamic; simtime=""; output=""; chunk=""; resort=""; slack=""; unpin=0; binary=build/nosig; legacy=0; reference=""; build=1
while getopts "d:n:s:p:t:o:c:r:a:ub:lR:" o; do
  case "$o" in
    a) slack="$OPTARG" ;;
    R) reference="$OPTARG" ;;
    b) binary="$OPTARG"; build=0 ;; l) legacy=1 ;;
    d) desc="$OPTARG" ;; n) notes="$OPTARG" ;; s) store="$OPTARG" ;; p) sched="$OPTARG" ;;
    t) simtime="$OPTARG" ;;
    o) output="$OPTARG" ;; c) chunk="$OPTARG" ;; r) resort="$OPTARG" ;; u) unpin=1 ;;
    *) echo "usage: $0 [-d desc] [-n notes] [-s store] [-p sched] [-t sim_time_s] [-c chunk] [-r period] [-u] [-o file] [-b binary] [-l] [-R reference.jsonl] <scenario> <threads...>" >&2; exit 2 ;;
  esac
done
shift $((OPTIND - 1))
[ $# -ge 1 ] || { echo "usage: $0 [options] <scenario> <threads...>" >&2; exit 2; }
[ -z "$output" ] || mkdir -p "$(dirname "$output")"
scenario="$1"; shift
config="$scenario"; [ -f "$config" ] || config="configs/$scenario.json"
[ -f "$config" ] || { echo "no such scenario: $scenario" >&2; exit 2; }
name="$(basename "$config" .json)"

[ "$build" = 0 ] || scripts/build.sh release >/dev/null
[ -x "$binary" ] || { echo "not an executable: $binary" >&2; exit 2; }
binary_hash="$(sha256sum "$binary" | cut -d ' ' -f 1)"
commit="$(git rev-parse --short HEAD)$(git diff --quiet -- src tools CMakeLists.txt cmake third_party || echo '+dirty')"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
extra=(); [ -n "$simtime" ] && extra=(--sim-time "$simtime")
if [ -n "$chunk$resort$slack" ]; then
  python3 - "$config" "$tmp/config.json" "$chunk" "$resort" "$slack" <<'PY'
import json, sys
config = json.load(open(sys.argv[1]))
engine = config.setdefault("engine", {})
if sys.argv[3]: engine["chunk"] = int(sys.argv[3])
if sys.argv[4]: engine["resort_period"] = int(sys.argv[4])
if sys.argv[5]: engine["sticky_slack"] = float(sys.argv[5])
with open(sys.argv[2], "w") as f: json.dump(config, f)
PY
  config="$tmp/config.json"
fi
notes="development only; binary_sha256=$binary_hash; sim_time=${simtime:-config}; chunk=${chunk:-config}; resort_period=${resort:-config}; sticky_slack=${slack:-config}; ${notes}"
pinargs=(); [ "$unpin" = 1 ] && pinargs=(--no-pin)

run2() {  # run2 <tag> <args...> -> prints "wall1 wall2 events"
  local tag="$1"; shift
  for i in 1 2; do
    "$binary" --config "$config" --seed 1 "${extra[@]}" --out "$tmp/$tag.jsonl" "$@" >/dev/null
  done
  python3 - "$tmp/$tag.jsonl" <<'PY'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
assert len(rows) == 2 and rows[0]["events"] == rows[1]["events"], "event counts differ between runs"
print(rows[0]["wall_s"], rows[1]["wall_s"], rows[0]["events"])
PY
  [ -z "$output" ] || cat "$tmp/$tag.jsonl" >> "$output"
}

row() {  # row <threads> <wall1> <wall2> <events> <serial_mean> <notes>
  python3 - "$commit" "$desc" "$name" "$@" <<'PY' >> results/perf_log.csv
import csv, sys
commit, desc, scen, threads, w1, w2, events, serial_mean, notes = sys.argv[1:10]
w1, w2, events, serial_mean = float(w1), float(w2), int(events), float(serial_mean)
mean = (w1 + w2) / 2
speedup = f"{serial_mean / mean:.3f}" if mean > 0 and serial_mean > 0 else ""
eps = f"{events / mean:.0f}" if mean > 0 else ""
csv.writer(sys.stdout, lineterminator="\n").writerow(
    [commit, desc, scen, threads, f"{w1:.4f}", f"{w2:.4f}", f"{mean:.4f}", speedup, eps, notes.strip()])
PY
  tail -n 1 results/perf_log.csv
}

serialargs=(); [ "$legacy" = 0 ] || serialargs=(--test-legacy-heap)
if [ -n "$reference" ]; then
  cp "$reference" "$tmp/serial.jsonl"
  read -r s1 s2 sev < <(python3 - "$tmp/serial.jsonl" <<'PYREF'
import json,sys
r=[json.loads(l) for l in open(sys.argv[1])]
assert len(r)==2 and all(x['engine']=='serial' for x in r)
assert r[0]['config_hash']==r[1]['config_hash']
print(r[0]['wall_s'],r[1]['wall_s'],r[0]['events'])
PYREF
  )
  [ -z "$output" ] || cat "$tmp/serial.jsonl" >> "$output"
else
  read -r s1 s2 sev < <(run2 serial --engine serial "${serialargs[@]}")
fi
smean="$(python3 -c "print(($s1+$s2)/2)")"
[ -n "$reference" ] || row 1 "$s1" "$s2" "$sev" "$smean" "engine=serial binary=$binary legacy=$legacy host=$(hostname -s) ${notes}"
pilotargs=()
if [ "$sched" = static-sa ] || [ "$sched" = static-oracle ]; then
  python3 scripts/placement_pilot.py "$config" "$tmp/pilot.csv" --binary "$binary" "${extra[@]}"
  pilotargs=(--oracle-load "$tmp/pilot.csv")
fi
for t in "$@"; do
  read -r w1 w2 ev < <(run2 "p$t" --engine parallel --store "$store" --sched "$sched" --threads "$t" "${pinargs[@]}" "${pilotargs[@]}")
  [ "$ev" = "$sev" ] || { echo "EVENT COUNT MISMATCH at T=$t: $ev vs serial $sev" >&2; exit 1; }
  python3 - "$tmp/serial.jsonl" "$tmp/p$t.jsonl" <<'PY'
import json, sys
sys.path.insert(0, "scripts")
from count_invariance import counts_equal, counts_of
serial = json.loads(open(sys.argv[1]).readline())
for line in open(sys.argv[2]):
    assert json.loads(line)["config_hash"]==serial["config_hash"], "reference config hash mismatch"
    assert counts_equal(counts_of(serial), counts_of(json.loads(line))), "count invariance failed in benchmark"
PY
  row "$t" "$w1" "$w2" "$ev" "$smean" "engine=parallel store=$store sched=$sched binary=$binary host=$(hostname -s) ${notes}"
done
