# Experiment campaign guide

`scripts/exp.py` uses only Python's standard library and runs with `python3` on the servers.
`experiments.yaml` is JSON syntax, which is also a valid YAML 1.2 subset; this avoids a PyYAML
dependency on machines that do not have `uv`. No dependency or lockfile change was needed.

## Prepare the generated configs

Run the config generator on the machine that will run the campaign. It reads online physical
cores from `lscpu -p=CPU,CORE,SOCKET,ONLINE` and generates powers of two through that count,
plus the maximum. On gpu4 this creates `W1`, `W2`, `W4`, `W8`, and `W16` for both modes; the
driver reads the core count again when it expands the grid. `W_max` has the M population and
smaller W configs scale satellite planes and stations per region with thread count.

From a workstation preparing the gpu4 checkout, the same value can be queried without a
hard-coded core count:

```sh
python3 scripts/gen_configs.py --lscpu-host gpu4
python3 scripts/exp.py --dry-run --lscpu-host gpu4
```

Generated configs include E7's source-rate sweep, E9's cutoff variants, and `M_long` for E2.
If `configs/micro_race.json` exists, E9 variants are cloned from it. Since that canonical P3
config is not in this worktree yet, the generator currently writes a valid one-satellite,
three-station memory scaffold. Regenerate the E9 files after P3 supplies the canonical race
scenario, before running E9.

## Run and resume

Build the Release simulator after the engine phases are complete. Run the Make targets from the
gpu4 checkout; campaigns automatically start in detached tmux sessions there. For a checkout
already synchronized to `~/nosig` on gpu4, a workstation can queue one experiment remotely:

```sh
python3 scripts/exp.py --experiment E3 --remote-host gpu4
```

`--remote-host` starts a tmux session on the remote checkout. Use the project's normal remote
sync/build workflow first so that checkout contains the desired branch and Release binary.
The session log is `~/nosig/logs/nosig-e3.log`; inspect it with `tail -n 20` or `tmux ls`.
On gpu4, `make e3` starts the local `nosig-e3` session. Add `--foreground` to
`scripts/exp.py` only when an attached terminal is intended.

Available targets are `make e1`, `make e2`, `make e3`, `make e4`, `make e5`, `make e6`,
`make e7`, `make e8`, and `make e9`. `make all-experiments` launches the complete grid in
one tmux session and processes points sequentially. E6 reuses E5's C1584 rows, so `make e6`
resumes E5 and does not create duplicate runs. `make exp-dry-run` prints a plan using the
machine where it is invoked. `make process-e1-traces` and `make process-e2-traces` analyze
repetition-1 traces already under `results/analysis/traces/` without starting the simulator.

E1 and E2 each run once per `(config, seed)`. Their event streams and traces are deterministic
for a fixed config and seed; repeated operations CSVs were byte-identical. These experiments
measure the E1 must-merge bound and E2 workload imbalance from traces, not wall-clock performance,
so timing repetitions would only duplicate large files and produce the same analysis. The
experiment spec rejects `trace: true` with `repetitions > 1`.

Every output line is appended to `results/raw/<exp>/<hostname>.jsonl`. The driver never edits
or removes a raw file. It writes the one-based repetition number, canonical variant string,
physical core count, CPU model, input-config SHA-256, and config metadata into `extra`; in
particular, `extra.rep` is the repetition key. A non-traced point is resumed only when its result
has the same build git hash, config-source fingerprint (and a non-empty simulator `config_hash`),
engine/store/scheduler/observation variant, thread count, seed, and repetition. A traced E1/E2
point is done only when its compact products, matching manifest, and matching raw result row
exist. The manifest and retained small result_line.json preserve the simulator result across a
crash after pruning but before appending to results/raw/; resume appends that saved row rather
than rerunning or silently skipping the point. Trace config hashes and seeds are checked against
retained trace metadata and the saved result line. A source config or seed mismatch is refused.
Reusing products from a different simulator git hash prints a warning and leaves that identity
recorded in the manifest. Result JSONL remains append-only; deduplication checks host-specific
files before adding a traced row.

The driver takes a short serial probe before the campaign to identify the binary's git hash
and reject `git_dirty=true` or non-Release results. It checks those fields on every actual
result too. Pass `--allow-dirty` to override both checks. Exit code 3 is recorded as a skipped
variant, so a not-yet-implemented parallel store does not fail the rest of a grid. Before each
probe, pilot, or campaign run, the driver checks one-minute load below 0.5 and that no other
user process exceeds 5% CPU. A busy check is timestamped to stderr and retried after 60 seconds.
The driver's own process and launched campaign processes are ignored. E1/E2 serial traces are
stored in unique directories under `results/analysis/traces/`; E1/E2 JSONL result lines remain
in `results/raw/e1/` and `results/raw/e2/`.

After each traced simulator run, the driver immediately runs `build/strict_bound` (E1) or
`build/imbalance` (E2), validates every required product, saves the result line and manifest,
and prunes `ops.csv.gz` plus any trace-directory file larger than 200,000,000 bytes.
`trace.json` and small trace metadata remain; pruning fails if the remaining trace directory
is over 200 MB. A failed or interrupted simulator/analysis exits nonzero, terminates its child
process group, and removes partial traces, products, and staging files. Signal handlers cover
SIGINT, SIGTERM, and SIGHUP. A live watchdog polls disk free space and trace-directory size
during simulator runs and analyzer staging; it aborts below 30 GB free or above 1.5 times the
per-config trace estimate. E1 retains its per-window CSV and JSON summary. E2's 1.93 GB
`E2_M_long.csv` plotting intermediate is generated only in a temporary analysis directory,
streamed into `E2_M_long_heatmap.csv.gz` (sparse 100 ms per-LP rows), then
discarded. `E2_imbalance.csv`, `E2_M_long_oracle_load.csv`, and a summary JSON are retained.
`make figures` and `analysis/` read these compact products and do not need raw traces or the
large intermediate. A pre-existing top-level `E2_M_long.csv` over 200 MB is also removed once
the replacement products validate.

E1 `strict_bound` connects LPs that operate on the same live state within each exact lookahead
window; the must-merge bound is `window_events / largest_component_events`. Its reported mean
is event-weighted, and partial final windows remain in the CSV but are excluded from summaries.
E2 reads the 10 ms per-LP event bins, applies fixed geographic, SA, and whole-run oracle LP
placements, and groups loads into consecutive 100 ms bins. Each imbalance ratio is
`max_thread_events * thread_count / events`; the reported value is the median over nonempty
100 ms bins. These definitions follow the P4 trace analysis.

E1/E2 can run on a different lab host because they are not timing measurements. Explicitly
pass `--allow-non-main-host` with `--experiment E1` or `--experiment E2`; the flag is rejected
for timing grids. The result line's `extra.allow_non_main_host` and each trace manifest record
the permission and configured main host. Timing campaigns still require `main_host` (gpu4).
For trace analysis without rerunning, use `--process-existing-traces --experiment E1` or `E2`;
this searches the standard trace directories for repetition 1, applies the same disk guard and
watchdog during analysis, and creates the same products and manifests. It also removes bulky
streams from older repetition directories only after confirming their trace metadata and
analysis input files are byte-identical to repetition 1; differing traces are left intact.

### Trace space estimates and guard

`experiments.yaml` stores decimal GB estimates per traced config. S estimates round up the P4
compressed operations streams (34.2 MB direct, 44.6 MB memory) to 0.1 GB each. M_direct uses
4 GB and M_memory 7 GB, rounded above the observed 3.5 GB and 5.9 GB. L_direct uses 20 GB,
above the observed 16.5 GB. L_memory is estimated at 40 GB: P4's full-duration L_memory event
count was 2.602 billion versus 1.400 billion for L_direct, scaling 16.5 GB to about 30.7 GB;
40 GB allows roughly 30% headroom. M_long is estimated at 0.5 GB: its 35.6 million events are
about 10.2% of M_direct's 347.6 million, scaling 3.5 GB to 0.36 GB before rounding up. These
are full-config estimates, not the shorter P4 trace caps.

Before preflight and again immediately before every traced run, `shutil.disk_usage` checks the
filesystem that will hold the trace. The guard requires the 1.5x trace allowance plus analysis
staging plus the 30 GB reserve. E1 staging is budgeted at 0.2 GB. E2 staging is
2.5 GB for the former 1.93 GB long CSV plus conversion overhead. Thus the worst single point
is L_memory: the estimate gives 40.2 GB of trace and analysis staging; the 1.5x watchdog
high-water allowance is 60.2 GB, so at least 90.2 GB must be free before it starts to preserve
the reserve at that limit. E2 M_long's estimate plus staging is 3.0 GB; its 1.5x high-water
allowance is 3.25 GB and requires 33.25 GB free. Traces run sequentially and bulky raw data is
deleted after each analysis, so the campaign does not accumulate five copies per point. The final compact E2
products and all E1 per-window products remain available for figures.

The active watchdog repeats the free-space check during each traced run and analyzer stage,
and also stops a run if the growing trace directory exceeds 1.5 times that point's estimate.
The 30 GB floor is checked on both the trace and staging filesystems when they differ. Existing
trace processing uses the same preflight guard, then polls throughout analysis; it does not
start a new trace run.

Trace summaries carry a trace_complete flag, observed/expected window or bin counts, event
totals, and warnings. A shortened trace is reported by fig_e1_e2_why.py on stderr and
represented by the traceInputsComplete macro in numbers.tex; missing completeness metadata is
reported and leaves that macro as a placeholder.

For E5's static-oracle placement, the driver creates a serial pilot trace if its per-config
load file is absent. It aggregates `lp_bins.csv.gz` to a `lp,events` CSV under
`results/analysis/oracle_load/` and passes that file using `--oracle-load`.

## Placeholder calibration and gpu4 dry-run

The serial wall-time table is explicitly placeholder data: seconds for the named 60-s,
`1e9 Hz` scenario. E7 scales by source rate; `M_long` scales by both its configured rate and
600-s duration; weak-scaling estimates scale with W's thread count. Parallel time assumes
60% efficiency. The estimates exclude setup, idle waits, and pilot-trace overhead.

| Calibration key | Placeholder serial seconds |
|---|---:|
| S direct | 0.25 |
| S memory | 0.45 |
| M direct | 2.00 |
| M memory | 4.00 |
| L direct | 15.00 |
| L memory | 25.00 |
| micro-race | 0.02 |

`python3 scripts/exp.py --dry-run --cores 16` expands the current full grid. The revised E1/E2
points total seven runs instead of the old 35. The complete current spec estimates 1,957 runs
and 1.3973 machine-hours, well inside the 60-hour budget:

```text
Experiment plan on gpu4 (16 physical cores)
Calibration: PLACEHOLDER serial wall times; 60% parallel efficiency; no idle waits included.
E1: 6 runs, 0.0128 machine-hours
E2: 1 runs, 0.0001 machine-hours
E3: 630 runs, 0.8940 machine-hours
E4: 50 runs, 0.0043 machine-hours
E5: 210 runs, 0.0777 machine-hours
E6: 0 additional runs, 0.0000 machine-hours (shared with E5)
E7: 140 runs, 0.0694 machine-hours
E8: 120 runs, 0.0924 machine-hours
E9: 800 runs, 0.2466 machine-hours
TOTAL: 1957 runs, 1.3973 machine-hours
```

The full total differs from the earlier P7 dry-run because the current E5 grid has 21
store/scheduler variants per config (210 runs at five repetitions). These are planning estimates
only. Replace the calibration table after the first serial timing runs; do not treat the
placeholder rates as experimental results.

## Analysis outputs

`make figures` runs one script per figure/table and `analysis/write_numbers.py` for
`paper_figs/numbers.tex`. All plotted/table values and macros come from `results/raw` or
`results/analysis`; absent inputs become `\\PH{--}` with a stderr warning. E1 uses its single
deterministic per-window CSV. The E2 heatmap uses the compact 100 ms per-LP file, and the
`imbalanceStaticM` macro uses the median of the 100 ms `static-oracle` ratios at maximum thread
count in `E2_imbalance.csv`. The figure style is
serif 8 pt, Okabe-Ito colors, PDF, no in-figure titles, and NoSig uses a blue circle in scaling
and bias plots. Scenario labels in plots and tables are `C144`, `C528`, and `C1584`.

E8 table values are means with Student-t 95% confidence intervals over seeds. Its two-sample
KS p-values compare direct-mode QBER and memory-mode deferred fidelity against Serial; counts
are marked identical only after comparing the complete `metrics.counts` object for every run
with the Serial result at the same config hash, mode, seed, and repetition. E9 plots paired
parallel-minus-serial fidelity differences over seeds and reports their 95% confidence
intervals by scenario, cutoff, and observation mode.

The extra macros for existing eval TODOs are `\\centralSaturationThreads` (first adjacent
thread-count step where Central's speedup gain is below 10%), `\\centralManagerWaitPct`
(C1584 Central/dynamic lock phase share), `\\staticBarrierWaitPct` (mean C1584 Order-free
static-placement barrier share), `\\orderfreeLockWaitPct` (C1584 Order-free/dynamic lock
share), and `\\eventsPerWindowHalfEffThreshold` (smallest E7 work/window point after which all measured
larger points exceed 50% efficiency). Missing measurements remain placeholders.

`fig_e0_sequence.pdf` is emitted only when E0 rows exist. No P8 script edits files under
`paper/`; the generated macro file is `paper_figs/numbers.tex` for the P10 integration step.

The P7 E5/E6 rows do not specify a mode. This driver uses direct mode so E6 has one speedup
per store/placement cell; strong scaling and correctness still include the required direct and
memory modes. E1's strict-bound macros combine both modes, while the why figure keeps their
bars separate.


## P6 manager core budgets and placement pilots

The tracked experiment specification is `experiments.yaml` (JSON syntax), rather
than `experiments.json`. `scripts/exp.py` caps and deduplicates all worker points at
`physical_cores - manager_threads`: central uses cores-1, sharded uses cores-k
(`engine.shards`, default 4), and orderfree/globallock use all cores. Fewer than one
remaining worker is an error. Managers get the physical CPUs immediately after the
workers; a pinned run that exceeds the budget fails. Both worker and manager CPU
lists are saved in each result. Speedup still uses the optimized serial baseline.

Both static-oracle and static-sa use a complete serial pilot for the same config,
seed and LP layout. `scripts/placement_pilot.py` writes dense event totals and the
`.sa.json` sidecar documented in AGENTS.md. The driver exports these directly from
`--pilot` output and includes zero-load LPs; it does not need a large operation trace.
Static-SA starts from deterministic event-total LPT, then minimizes normalized squared
per-worker event load plus normalized squared resident-memory budget and the fraction
of station-pair traffic crossing workers. It makes 20,000 fixed-draw proposals using
`rng_stream::kPlacementSA`, retaining the best map seen. The pilot seed controls that
independent RNG stream and never consumes an LP's draws.

Local P6 measurements are development results; see P6_REPORT.md for horizons,
core budgets, build switches, raw evidence outside `results/raw/`, and phase semantics.
