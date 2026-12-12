# nosig: order-free parallel simulation of satellite quantum networks

Course research project (NTU Parallel Programming 2026). Paper due 2026-12-04 (course
deadline). Multithreaded conservative parallel discrete-event simulator (PDES) for
satellite-ground quantum networks, plus baselines, experiment drivers and plotting scripts.
Full plan, phase order, gates and phase prompts: PLAN.md. Paper: paper/ (do not edit it except in phase P10).

This file is read by every agent working in this repo (Claude Code through CLAUDE.md, codex
directly). It holds the spec and the working rules. Rules that only the lead agent follows are
in CLAUDE.md.

## The invariant everything depends on
- Every qubit has exactly one owner LP at any simulation time. Only the owner operates on it.
- Ownership moves only through a timestamped event whose delay is >= the lookahead L
  (e.g. a photon flying from a satellite to a ground station).
- Consequence (the paper's theorem): operations that different LPs apply to the same
  multi-qubit state act on disjoint subsystems and commute (no-signaling). Shared quantum
  states therefore need atomicity (locking), NOT timestamp ordering across LPs.
- Exception: non-physical oracle reads (e.g. fidelity computed from the density matrix) do
  not commute. They are allowed only on retired qubits and are evaluated at window barriers
  (retire-and-defer). The naive observation mode exists only to measure the bias this
  rule prevents.
- Never write code where an LP mutates a qubit it does not own. Check it with
  NOSIG_ASSERT_OWNER in Debug builds.
- Protocol decisions never depend on another LP's measurement outcome except through a
  classical message. Therefore, for the same seed, event counts, pair counts, deliveries
  and discards are IDENTICAL across engines, stores, schedulers and thread counts. Only
  outcome-based metrics (QBER, fidelity) may differ, and only statistically. A mismatch in
  counts is a bug.
- Every random decision consumes a fixed number of draws from the LP's RNG, whatever the
  state values, so RNG streams stay aligned across engines and interleavings.

## Build, test, run
    cmake -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build -j
    cmake -B build-tsan -DCMAKE_BUILD_TYPE=Debug -DNOSIG_TSAN=ON && cmake --build build-tsan -j
    ctest --test-dir build --output-on-failure
    ./build/nosig --config configs/M_direct.json --engine parallel --store orderfree \
        --sched dynamic --threads 32 --seed 1 --out results/raw/dev.jsonl
    scripts/check.sh      # Release + TSan build, ctest, count invariance; run before any merge
    scripts/build.sh release|tsan|debug   # same builds, but picks the compiler: g++ >= 11, clang++,
                          # or zig c++ on machines without a system compiler (the dev laptop)
    make test-analysis    # analysis regressions, generated configs, and acmart table widths
    make paper-sync       # P10: copy paper_figs PDF and TeX outputs into paper/
    build/nosig-snapshot CONFIG SEED  # exact t=0 geometry/pairing JSON for external adapters
    python3 scripts/sequence_snapshot.py configs/S_memory.json --out /tmp/snapshot.json
    scripts/run_sequence_snapshot.sh --procs "1 2 4" --reps 3 --sim-time 0.1 --out /tmp/psq.jsonl
    scripts/run_psq_vs_nosig.sh --host-cores 4 --reps 1 --horizon 0.1 --out-dir /tmp/e17
    make psq-compare PSQ_INPUT=/tmp/e17 OUT=/tmp/e17/figures

## Layout
    src/core      types (sim_time_t), per-LP RNG, config loader, CLI options, result writer
    src/quantum   density matrices, local ops, Bell-state measurement
    src/store     pair stores: serial, orderfree, central, sharded, globallock
    src/model     orbits, contact plan, channels, satellite and ground-station LPs, metrics
    src/engine    serial engine, parallel engine, barrier, schedulers
    tools/        nosig-contacts, strict_bound, trace analysis
    tests/        doctest unit and integration tests
    configs/      JSON scenarios: S, M, L x direct, memory; M_long; micro_race; micius
    scripts/      experiment driver, machine info, server helpers, SeQUeNCe baseline
    analysis/     one Python script per paper figure or table -> paper_figs/ and numbers.tex
    results/raw/  JSONL results (commit them; append only)
    results/perf_log.csv   development performance log
    docs/         BRIEF, PROGRESS, RETRO, QUESTIONS, REVIEWS, HANDOFF, PAPER_DELTA, RESULT_SCHEMA (.md)
    third_party/  doctest.h 2.4.11, nlohmann/json.hpp 3.11.3
    pyproject.toml, uv.lock   Python environment for analysis/ (uv sync; uv run ...)
    .claude/      Claude Code subagents (scout, analyst, reviewer, debugger) and the guard hook

## Conventions
- C++20, CMake. Dependencies: vendored doctest and nlohmann/json single headers only.
- Threads: std::thread plus our own barrier. No OpenMP inside the engine.
- Simulation time: int64 nanoseconds (sim_time_t). Never double for event times.
- RNG: xoshiro256++ per LP, seeded from (global seed, LP id). No global RNG in models.
- Hot path: no heap allocation per event (object pools); events are small POD structs.
- All physics parameters come from the config. No magic numbers in model code.
- Python (analysis, driver): a uv-managed virtual environment; dependencies pinned in the repo.
- Every run appends one JSON line: git hash, config name and hash, engine, store, sched,
  obs mode, threads, seed, sim time, wall time, events, windows, per-phase time breakdown,
  metrics, hostname, compiler flags.
- Paper names for scenarios: S -> C144, M -> C528, L -> C1584. Analysis output uses paper names.
- Result line format: docs/RESULT_SCHEMA.md. Counts that must be identical across variants go
  under metrics.counts; outcome-based metrics go under metrics.outcomes.
- Config files: unknown keys are errors; defaults live in src/core/config.hpp. The config hash
  covers the full struct after defaults and the --sim-time override.
- Random draws: use the helpers of src/core/rng.hpp (one draw each). No <random> distributions,
  no rejection loops. Stream ids that are not LP ids are listed in rng_stream.
  Never put two draws in one expression or argument list (f(rng.uniform(), rng.uniform())):
  the evaluation order is unspecified and differs between GCC and Clang. One draw per statement.
- Quantum operations: src/quantum/dm2.hpp (inline). Channels take no RNG; measure() and bsm()
  take the owner's RNG and consume exactly one draw. fidelity_phi_plus is an oracle read and
  may be called only by the observation module.
- Floating point: built with -ffp-contract=off and never -ffast-math, so results do not depend
  on inlining or the compiler's choice of fused multiply-add.
- Source files under src/ and tests/ are globbed by CMake: adding a file needs no CMake edit.
  Tools are listed in tools/CMakeLists.txt.
- Do not weaken or delete tests to make them pass. If a spec looks wrong, stop and say so.
- Update this file when an interface changes.

## Variants
- engine serial: one global timestamp order (time, src_lp, seq), represented by a monotone radix priority queue; no locks or windows. Best-serial baseline. The old binary event heap is retained behind `Options::serial_legacy_heap` for tests (CLI `--test-legacy-heap` only when NOSIG_TEST_HOOKS is enabled).
- engine parallel x store {orderfree, central, sharded, globallock}
  x sched {static-geo, static-sa, static-oracle, dynamic, dynamic-claim}. Ours = orderfree + dynamic.
- `dynamic` uses sticky per-worker LP lists, initially contiguous static-geo blocks. Workers
  claim their own list in chunks, then steal cyclically from the other lists. Phase-B drain
  and minimum scans use the LP owner; owners change only at barrier B after all outboxes drain.
  Every `resort_period` rounds (default ceil(log2 n), 0 = every round), sticky LPT uses
  period event totals: LPs in descending load go to the lightest worker (ties: worker id),
  except that an LP stays with its previous owner when that owner's assigned load is within
  `engine.sticky_slack * target` of the lightest (slack defaults to 0.02, finite and >= 0).
  Zero-load LPs keep their owner. Lists sort by descending load, ties by LP id; period
  counters reset on reassignment and 64-byte claim cursors reset every round.
- `dynamic-claim` preserves the global sorted array/shared atomic cursor and `lp % T`
  drain routing. It re-sorts using the last round's event counts at the same period.
  `engine.chunk=0` resolves to 1 for both dynamic schedulers. Scheduler knobs never
  change events or counts. Sticky result extras record reassignments, moves and steals.
- obs mode {deferred (default), naive}. Both engines always report terminal fidelity when
  applicable. Only naive mode adds delivery-time reads to metrics and traces.
  `extra.delivery_time_reads` explicitly counts those reads in either mode.
- Per-LP queues of the parallel engine: direct mode keeps binary heaps; memory mode uses monotone
  per-LP radix queues (`src/engine/lp_radix_queue.hpp`), selected once per worker. Radix queues
  reject negative and regressing timestamps in all builds. The serial radix queue commits its
  minimum on peek; the parallel one commits only on pop, so an earlier cross-LP arrival after a
  future peek is legal. Event order within an LP is (time, src_lp, seq) in every case.
- `--oracle-load FILE` (P5): CSV with header `lp,events`, followed by exactly one row for
  every LP in ascending dense LP-id order, including zero totals; counts are unsigned 64-bit
  integers from a complete pilot serial run with the same config/seed/LP layout. Produce it
  with `build/imbalance TRACE_DIR results/analysis`: `E2_M_long_oracle_load.csv`. Static-oracle
  uses LPT (descending events, tie lower LP id; assign to minimum total, tie lower thread id).
- Placement pilots: `python3 scripts/placement_pilot.py CONFIG OUTPUT.csv [--seed N]`
  runs a complete serial `--pilot` run. `OUTPUT.csv` is the existing dense `lp,events`
  format. `OUTPUT.csv.sa.json` has `seed`, `config_hash`, `lp_memory_counts` (one
  configured resident-memory budget per LP, 0 for satellites/direct mode), and
  `station_pair_counts` (sorted `[lower_station_lp,higher_station_lp,emitted_pairs]`
  rows, counted once at qubit-0 photon scheduling). `--sched static-sa` requires
  `--oracle-load OUTPUT.csv` (and its `.sa.json` sidecar). `--sched static-sa --oracle-load
  OUTPUT.csv` requires both files from the same config/seed; fixed LP-id proposal
  order and rng_stream::kPlacementSA make annealing reproducible. Pilots must use
  the same simulation horizon as the measured run. Pair counters are collected only
  with `--pilot`, so normal baseline timings pay no map-update cost.
  The serial pilot result also contains `extra.station_measurements` in dense ground
  station index order. The E17 comparison uses these measurements from one
  separate pilot per NoSig arm and scenario.
- Manager stores: central has 1 extra manager; sharded uses engine.shards or 4 when 0.
  With pinning, workers + managers must fit distinct physical cores. Manager CPUs follow
  worker CPUs. `extra.manager_threads` and `extra.manager_cpus` record the extra budget.
- Orderfree store free-state recycling: a worker keeps up to 2 batches (4096 states) on its
  own LIFO free list; further releases build a surplus chain that goes to the shared depot as
  one batch of 2048 in O(1) (no walk over the states); an empty worker first reuses its own
  surplus, then takes one depot batch, then grows a slab.
- PairStore adds default `barrier_phase(worker)`, `wait_s(worker)` (sampled seconds),
  and `instrumentation()` (result extras); the engine runs every store through this interface.
  `create_pair_near(..., station_lp)` is an optional placement hint, falling back to
  `create_pair`; the source keeps ownership until photon arrival. Manager stores hash
  the hub station in memory mode (first endpoint in direct mode), keeping hub BSMs local.
  They defer finalized-root observations and recycling to acknowledged phase-B flushes.
- `NOSIG_NO_INSTR` removes phase clocks, wait samples and per-window telemetry;
  `NOSIG_PAD_QUEUES` controls 64-byte per-LP heap headers. `scripts/build.sh` also
  accepts `noinstr`, `unpadded` and `profile` for controlled development measurements.
- Trace metadata is `trace.json`; `window_bins.csv.gz` gives exact per-LP lookahead-window
  event counts for `[0, trace.max_ops_time_s)`. `lps.csv` satellite coordinates are their
  time-zero subpoints, region -1 (one satellite group), with LP id as index_in_region.
- The rebuttal satellite adapter uses native Parallel SeQUeNCe MPI groups and its C++
  quantum manager. `SEQUENCE_HOME` (or `--sequence-home`) can point to another NoSig
  checkout's pinned P9 installation, reused read-only. Snapshot results use the base
  result envelope with `engine=sequence-parallel`; external counters and protocol
  fidelity live in `extra`, never in NoSig's invariant counts. See
  `docs/PSQ_SATELLITE.md` for mapping limits and result-field semantics.
- E17 `scripts/run_psq_vs_nosig.sh` runs normal NoSig, native snapshot MPI, and
  frozen NoSig at one common horizon. Each timing run gets a subset of the
  inherited affinity with one logical CPU per physical core. The native C++
  manager and MPI ranks share that budget. The optional `M_memory` arm suite
  is admitted after its first one-rank native run completes within the set limit.

## Model in one paragraph
Walker-delta LEO constellation (circular orbits, no inter-satellite links) over ground
stations clustered in four regions. Each satellite is an entangled-pair source: for each
assigned pair of visible ground stations it emits coincidences at rate R * eta_a * eta_b,
creating a Werner(F0) pair it owns and sending each half to a ground station (ownership
transfer, delay = slant range / c). Ground stations are LPs. In direct mode they measure on
arrival (BBM92, random Z or X basis). In memory mode stations alternate hub/leaf, satellites
pair a hub with a leaf, stations store halves in M memories (depolarizing decoherence with
T2, cutoff timer), hubs swap-ASAP once to make 2-hop pairs, and leaves consume delivered pairs
with a BBM92 measurement.

---

# 工作規則（所有 agent 都適用）

## 最高原則（違反任何一條，整份成果就沒有意義）
1. **課程規範至上**：以 `docs/Final_Project.pdf` 為準。PPoPP2026 模板、正文 10 頁以內、
   double-blind（論文中不能有作者名字、學校、能辨識身分的連結）、保留行號。論文 12/04 23:59 截止。
   有模糊地帶就先照最保守的做法，並回報給使用者判斷。
2. **正確性不變式不可破壞**（見上面 "The invariant everything depends on"）。計數不一致就是 bug，
   要找出原因，絕對不能放寬或刪掉測試讓它通過。
3. **絕不捏造數字**：論文裡每個實驗數字只能來自 `analysis/` 產生的 `numbers.tex` 和圖表。
   結果和論文預期不符時，回報使用者，論文那一段先留 TODO；不要改寫結論去配合數據，
   也不要挑數據去配合結論。
4. **論文主張的界線照 PLAN.md §1**：不能宣稱第一個平行量子網路模擬器、lazy decoherence、
   衛星的動態 lookahead、負載自適應排程、two-barrier window 引擎。
5. **P10 之前不改 `paper/`**：實作上不得不和論文 Method 描述不同的地方，記在 `docs/PAPER_DELTA.md`。

## Git
- 每個版本都必須能回溯。完成一個小改動就 commit，不要累積好幾個再一起交。
- phase 完成時 commit 訊息寫 `Pn: ...`，並打 tag `pn-done`。
- `results/raw/` 只能新增，不能刪除或覆寫。不改寫已 push 的歷史。

## 文件（docs/）
- `BRIEF.md`：課程規範與論文的整理（硬性要求、Method 對各元件的描述、主張清單、REVIEW.md 的 major issues），
  長度依內容決定。需要細節時才回原文查對應段落。
- `PROGRESS.md`：目前 phase、完成了什麼、下一步、每個決策和理由、選定的主機、最近一次 /usage 數字。
- `RETRO.md`：Gate 結果與檢討紀錄。
- `QUESTIONS.md`：要問使用者的問題、建議，以及回覆後的結論。
- `REVIEWS.md`：審查結果與每一點的處理方式。
- `HANDOFF.md`：交接文件（目前狀態、正在做什麼、下一步的具體指令、不能碰的東西、驗收方式、
  正在跑的實驗與 codex 任務的位置：主機、tmux session、worktree、branch、session id、輸出檔）。
  寫到一個全新的 session 只讀它就能接手的程度。
- `PAPER_DELTA.md`：實作與論文描述的差異，P10 處理。

## 量測與效能紀錄
- 開發期間每個和效能有關的改動，都 append 一列到 `results/perf_log.csv`，欄位：
  `commit, description, scenario, threads, wall_s_run1, wall_s_run2, wall_s_mean, speedup_vs_serial, events_per_s, notes`。
  `description` 用英文一句話。每個改動以 2 輪平均作為判斷依據（server 負載會波動）。
- 找瓶頸時以 result JSON 的 per-phase 時間（event processing、barrier wait、drain、lock wait、
  observation）為依據，不要用猜的。
- 正式實驗照 PLAN.md §4：5 次重複、只在閒置機器、只在主機上量。

## 輔助腳本
重複性的工作寫成腳本，不要每次重打指令。至少有：
- `scripts/servers.sh`：一次列出所有 server 的 load、實體核心數、使用者和行程。
- `scripts/check.sh`：Release＋TSan build、ctest、count invariance。任何合併前必跑。
- `scripts/bench.sh <scenario> <threads...>`：build 後跑 2 輪，自動寫入 `perf_log.csv`。
- `scripts/remote.sh`：rsync 到指定主機、在 tmux 裡執行、查進度、拉回結果。

## 檢討
- 只在兩種時候檢討：效能調校（主要是 P5、P6）每 7 次迭代一次；Gate 沒過時。
  Gate 通過時只在 `RETRO.md` 記一行（數字、是否通過）。phase 結束不另外檢討。
- 要想清楚：成果符合預期嗎？是不是邊際效益遞減？方向對嗎？有沒有收益更大的方向？
  （例如 events per window 不夠時，合併都會區的 LP 提高 lookahead，可能比繼續調 lock 有效。）下一步怎麼做？
- 檢討是為了重新訂計畫，不是為了等待：寫進 `RETRO.md`，就照新計畫繼續。

## Gate 與何時詢問使用者
- **Gate 是量測點，不是停機點**：量完、記在 `RETRO.md`、回報結果，然後繼續做。處理方式見 PLAN.md §5：
  Gate A 不管結果如何，P5 照做；Gate B 的正確性項目是硬性要求，若只是加速不足，先做 stop-loss
  第一步並同時推進 P6；Gate C 超出預算時照優先順序自己砍實驗。
- 只有這些情況才問使用者：
  - 課程規範的模糊地帶；
  - 需要改變論文的主張或貢獻（例如 Gate A 上界接近核心數、Gate B 做完 stop-loss 第一步仍不足、
    實驗結果和論文預期矛盾）；
  - 缺少權限或資源（SSH 金鑰登入失敗、codex 無法登入、套件裝不了、所有 server 都滿載）；
  - 不可逆或破壞性的操作（刪除或覆寫 `results/raw/`、改寫已 push 的歷史、刪除別人的檔案或行程）。
- 問的方式：一次講清楚背景、選項和建議，同時寫進 `QUESTIONS.md`。等待時只有相關的那條線暫停，
  其他照常推進。3 小時內沒回覆、而且可以回頭修正的問題，就採用建議並記在 `PROGRESS.md`；
  涉及論文主張或不可逆操作的問題一定要等，但只有那件事等。

## 機器
- server 記錄在 `~/.ssh/config`（gpu1–gpu4.fgcn.csie.ntu.edu.tw）。專題是 CPU-bound，不用 GPU。
- 一律用 SSH 金鑰登入。不要把任何密碼寫進 prompt、腳本、repo、log 或 commit。
- 主機記在 `PROGRESS.md`。所有正式效能數字只在主機上量；其他機器做開發、多 seed 正確性測試和 trace。
- 這些是實驗室共用的 server：別人在跑時不要佔滿所有核心；正式量測只在閒置時做，夜間優先。
- 長時間的工作放在 tmux 或 nohup 裡，並定時檢查。

## 如果你是被分派子任務的 codex
- 只在指派給你的 worktree 和 branch 裡工作；先讀本檔和 PLAN.md 對應的 phase。
- 做到該 phase 的 "Done when"；小步 commit。
- 跑測試和 build 時只看失敗的部分，不要把整段成功輸出讀進 context。
- 不修改 `paper/`、`results/raw/`；不放寬測試；不 merge 到主分支（由 Claude 審查後合併）。
- 不要再呼叫其他 agent，也不要排程喚醒；那是 Claude 的職責。
- 完成時在指定的輸出檔寫：做了什麼、怎麼驗證的、未解問題。
- 如果你的任務是審查：只讀不改，輸出問題清單，每點標嚴重度和具體位置。
