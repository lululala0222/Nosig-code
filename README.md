# NoSig: Unpinning Shared Quantum State for Parallel Simulation of Satellite Quantum Networks

Code release for the NoSig paper (NTU Parallel Programming 2026, paper #4).
Authors: Wei-Chia Hsieh and Yi-Ting Liao.

NoSig is a multithreaded conservative parallel discrete-event simulator (PDES) for
satellite-to-ground entanglement distribution. A Walker-delta LEO constellation distributes
entangled pairs to ground stations in four regions, either measured on arrival (*direct* mode,
BBM92) or stored, swapped and consumed (*memory* mode). Each logical process (LP) is one
satellite or one ground station. Every qubit has exactly one owner LP. Ownership moves only
through a timestamped event whose delay is at least the lookahead (a photon flight), so
operations by different LPs on one shared state commute (no-signaling). The **order-free**
pair store therefore protects each shared state with a per-pair lock instead of a global state
manager. **Sticky** load-aware placement assigns LPs to worker threads.

This archive contains the simulator, the baselines, the experiment drivers, every raw result
used in the paper and its supplementary material, the analysis scripts that turn the results
into figures, tables and LaTeX number macros, and the camera-ready LaTeX source.

## Contents

| Path | What it is |
|---|---|
| `src/` | Simulator (C++20). `core` (time, RNG, config, CLI, result writer), `quantum` (2-qubit density matrices, Bell measurement), `store` (pair stores), `model` (orbits, contact plan, channels, satellite and station LPs), `engine` (serial and parallel engines, barrier, schedulers) |
| `tests/` | doctest unit and integration tests, including count invariance across engines |
| `tools/`, `bench/` | `nosig-contacts` (contact-plan summary), `nosig-snapshot` (t=0 export for Parallel SeQUeNCe), `imbalance`, `strict_bound`, micro-benchmarks |
| `configs/` | Scenario JSON files. `S`, `M`, `L` are the paper's C144, C528 and C1584; `configs/rebuttal/` holds the supplementary-material scenarios |
| `scripts/` | Build helpers, experiment driver (`exp.py` + `experiments.yaml`), config generator, Parallel SeQUeNCe setup and comparison, count-invariance checks |
| `analysis/` | One script per figure or table; writes PDFs, tables and number macros |
| `results/raw/eNN/` | Raw results: one JSON line per run (format: `docs/RESULT_SCHEMA.md`). `e9/gpu4.part00.jsonl` and `part01` are one file split at a line boundary to stay under GitHub's 100 MB limit; the analysis reads every `*.jsonl` |
| `results/analysis/` | Processed trace summaries used by the motivation and placement analyses |
| `results/machine/` | Recorded hardware and software of the measurement hosts |
| `camera_ready/` | Paper source (`main.tex`), supplementary material (`supplementary.tex`), generated figures/tables, and the audited timing exports of the submitted paper (`audit/`) |
| `third_party/` | Vendored single headers: doctest 2.4.11, nlohmann/json 3.11.3 |

Names in the code versus the paper:

| Paper | Code |
|---|---|
| C144, C528, C1584 | `S_*`, `M_*`, `L_*` configs |
| Serial | `--engine serial` |
| Order-free, Central, Sharded, Global lock | `--store orderfree`, `central`, `sharded`, `globallock` |
| Geo, SA, Oracle, Claim, Sticky | `--sched static-geo`, `static-sa`, `static-oracle`, `dynamic-claim`, `dynamic` |
| NoSig | `--engine parallel --store orderfree --sched dynamic` |
| Deferred / naive observation | `--obs deferred` (default) / `--obs naive` |

## Hardware and environment

All timing results in the paper and the supplementary material were measured on one host:

| Item | Value |
|---|---|
| CPU | Intel Xeon w5-3435X, 1 socket, 16 physical cores / 32 hardware threads, 1 NUMA node, 45 MiB L3, max 4.7 GHz |
| Memory | 125 GiB |
| OS | Ubuntu 24.04, Linux 7.0 (x86_64) |
| Compiler | GCC 13.3.0 (`-O3 -march=native -ffp-contract=off`, Release) |
| CPU frequency governor | `powersave` (as recorded; not changed) |
| Python (analysis) | >= 3.10 via `uv`; NumPy, SciPy, Matplotlib pinned in `uv.lock` (pandas only for the audit step) |

The full `lscpu`, core map, compiler and kernel records are in `results/machine/gpu4.txt`.
Every result line also stores its host name, git commit, compiler flags and configuration hash.

Timing protocol: the host had to be idle (the driver waits until the 1-minute load and other
users' processes fall below fixed limits), workers were pinned to distinct physical cores,
SMT siblings were left unused, seed 1, five repetitions per point. Speedup is mean Serial
time divided by mean parallel time; reported ranges vary only the parallel time.

The frozen-contact-plan study (E16) compares counts, not times, and ran on a development
host (`results/machine/yiting.txt`).

## Build and test

Requirements: CMake >= 3.16, a C++20 compiler (GCC >= 11 or Clang), Python >= 3.10 and
[`uv`](https://docs.astral.sh/uv/) for the analysis. Linux is assumed (thread pinning uses
`sched_setaffinity`).

```sh
cmake -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build -j
ctest --test-dir build --output-on-failure
```

`scripts/build.sh release|tsan|debug` builds the same targets and picks an available compiler.
`scripts/check.sh` builds Release and ThreadSanitizer versions, runs all tests in both, and
checks that event, pair, delivery and discard counts are identical across engines, stores,
schedulers and thread counts.

The default build uses `-march=native`; pass `-DNOSIG_NATIVE=OFF` for a portable binary.

## Run one simulation

```sh
# Serial reference
./build/nosig --config configs/M_direct.json --engine serial --seed 1 --out /tmp/run.jsonl
# NoSig on 16 worker threads
./build/nosig --config configs/M_direct.json --engine parallel --store orderfree \
    --sched dynamic --threads 16 --seed 1 --out /tmp/run.jsonl
```

Each run appends one JSON line: configuration and its hash, engine, store, scheduler, threads,
seed, wall time, events, windows, per-phase time breakdown, invariant counts
(`metrics.counts`), outcome metrics such as QBER and fidelity (`metrics.outcomes`), host and
compiler flags. For the same seed, `metrics.counts` must be identical for every engine, store,
scheduler and thread count. `./build/nosig --help` lists all options. Outside a git checkout the
recorded `git_hash` is `unknown`; the released raw results carry the commits they were measured at. Use `--sim-time` for a
shorter run.

## Reproduce the experiments

Set up the analysis environment once: `uv sync`. Experiments are defined in
`experiments.yaml` and run by `scripts/exp.py`, which waits for an idle host, pins threads, and
appends to `results/raw/eNN/<hostname>.jsonl`. Results are append-only. Timing experiments run
only on the configured main host (`gpu4`); on another machine pass `--main-host $(hostname)`.
`python3 scripts/exp.py --experiment E3 --dry-run` prints the grid and an estimated duration.

```sh
python3 scripts/gen_configs.py                      # generated configs (weak scaling, sweeps)
make e3                                             # or: python3 scripts/exp.py --experiment E3
python3 scripts/exp.py --experiment E10 --foreground
```

| Paper item | Experiment | Run | Analysis |
|---|---|---|---|
| Table 1 (workloads), motivation numbers | E1, E2 (traced Serial runs) | `make e1 e2` | `analysis/tab_workloads_fill.py`, `analysis/fig_e1_e2_why.py` |
| Table 2 (correctness, 20 paired seeds) | E8 | `make e8` | `analysis/tab_e8_correct.py` |
| Figure 4 (observation bias) | E9 | `make e9` | `analysis/fig_e9_bias.py` |
| Figure 5 top (direct strong scaling) | E3 | `make e3` | `analysis/audit_timings.py`, then `camera_ready/audit/regenerate_audited_results.py` |
| Figure 5 bottom (memory strong scaling) | E10 + E15 | `exp.py --experiment E10`, `E15` | `analysis/camera_ready.py` |
| Matched memory endpoints (16 cores) | e3m_matched | `scripts/matched_memory.py CHECKOUT OUT` | `analysis/tab_matched_memory.py` |
| Figure 6 (weak scaling) | E4 | `make e4` | `analysis/fig_e3_e4_scale.py` |
| Figure 7, Table 3 (phase breakdown, store x placement factorial), lock statistics | E5 | `make e5` | `analysis/fig_e5_breakdown.py`, `analysis/tab_e6_ablation.py` |
| Section 4.6 intensity sweep | E7 | `make e7` | `analysis/write_numbers.py` |
| Supplementary: memory placement | E11 | `exp.py --experiment E11` | `analysis/camera_ready.py` |
| Supplementary: 5.9 MHz calibration rate | E12 | `exp.py --experiment E12` | `analysis/camera_ready.py` |
| Supplementary: Sticky parameters | E13 | `exp.py --experiment E13` | `analysis/camera_ready.py` |
| Supplementary: horizons 15/60/600 s | E14, E18, E19 | `exp.py --experiment E14` (E18, E19) | `analysis/camera_ready.py` |
| Supplementary: Parallel SeQUeNCe on a snapshot | E17 | `scripts/setup_sequence.sh`, then `scripts/rebuttal/e17_gpu4.sh` | `analysis/psq_compare.py`, `analysis/rebuttal.py` |
| Supplementary: frozen contact plan | E16 | `scripts/run_e16.sh` | `analysis/rebuttal.py` |

`scripts/rebuttal/reb_gpu4.sh` is the exact queue used for E10-E19. The Parallel SeQUeNCe
setup clones its pinned commit (`c976ce8`) into `third_party/` and needs network access, `git`,
`uv` and an MPI installation; on hosts without InfiniBand set `UCX_TLS=self,sm`.
`docs/PSQ_SATELLITE.md` describes how the snapshot is mapped and what it cannot represent.

## Regenerate the paper's numbers, figures and PDFs

All numbers in the paper come from generated macro files, never typed by hand. One command
rebuilds every number, table and figure of the camera-ready paper and its supplementary material
from `results/`, then compiles both PDFs:

```sh
uv sync
make camera-ready
```

It runs, in this order:

1. `camera_ready/audit/regenerate_audited_results.py`: the submitted paper's timing products
   (Figures 5-7, Table 3, timing macros) from the audited exports in `camera_ready/audit/`.
   `analysis/audit_timings.py` produces those exports from `results/raw/e3`, `e4`, `e5` and `e7`.
2. `analysis/psq_compare.py` and `analysis/rebuttal.py`: Parallel SeQUeNCe, frozen-plan, horizon
   and lock-statistics macros.
3. `analysis/camera_ready.py`: memory strong scaling (the bottom row of Figure 5), the
   supplementary tables and the experiment-to-result table. It checks that the rows it uses come
   from the timing host, seed 1 and a single commit, and that every run of a workload reports
   identical counts.
4. `latexmk` on `camera_ready/main.tex` and `camera_ready/supplementary.tex`.

The generated `.tex` files are byte-identical to the committed ones. Regenerated figure PDFs can
differ in anti-aliasing with other Matplotlib versions. In `main.tex`, `\appendixtrue` prints
the supplementary material as an appendix instead of a separate PDF.

## License and third-party code

`third_party/doctest` (MIT) and `third_party/nlohmann` (MIT) keep their own licenses.
Parallel SeQUeNCe is not redistributed; `scripts/setup_sequence.sh` downloads it.
