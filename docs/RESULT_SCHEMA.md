# Result line schema (schema = 1)

Every run of `nosig` appends one JSON object on one line to the file given by `--out`
(`src/core/result.{hpp,cpp}`). `analysis/` and the experiment driver read only this format.
Bump `kResultSchema` and this file together when a field changes meaning.

## Top level

| Field | Type | Meaning |
|---|---|---|
| `schema` | int | schema version (1) |
| `timestamp` | string | UTC time the line was written, `YYYY-MM-DDTHH:MM:SSZ` |
| `git_hash` | string | commit of the build, refreshed at every build |
| `git_dirty` | bool | uncommitted changes in `src tools bench tests third_party cmake CMakeLists.txt` at build time. **Final experiments must have `false`.** |
| `hostname` | string | machine that ran it |
| `compiler` | string | e.g. `GNU 13.3.0` |
| `compiler_flags` | string | e.g. `-O3 -DNDEBUG -Wall -Wextra -Wpedantic -ffp-contract=off -march=native -std=c++20` |
| `build_type` | string | `Release`, `Debug` |
| `tsan` | bool | ThreadSanitizer build |
| `config_name` | string | scenario name (`S_direct`, ...). Paper names: S -> C144, M -> C528, L -> C1584 |
| `config_hash` | string | FNV-1a 64 of the canonical config (after defaults and `--sim-time`), 16 hex digits |
| `config_file` | string | path given to `--config` |
| `mode` | string | `direct` or `memory` |
| `engine` | string | `serial` or `parallel` |
| `store` | string | `serial`, `orderfree`, `central`, `sharded`, `globallock` |
| `sched` | string | `none` (serial engine), `static-geo`, `static-sa`, `static-oracle`, `dynamic` (sticky), `dynamic-claim` (legacy shared cursor) |
| `obs` | string | `deferred` or `naive` |
| `threads` | int | worker threads (1 for the serial engine) |
| `pinned` | bool | worker threads were pinned to physical cores |
| `seed` | uint | global seed |
| `sim_time_s` | number | simulated seconds |
| `wall_s` | number | wall time of the simulation loop only (setup and contact plan excluded). **Speedup = serial `wall_s` / this.** |
| `setup_s` | number | wall time before the loop (config, contact plan, LP construction) |
| `events` | uint | events handled. Must be identical across all variants for the same seed and config |
| `windows` | uint | synchronization rounds (0 for the serial engine). Identical across parallel variants |
| `lookahead_ns` | int | lookahead L |
| `phase_s` | object | wall seconds **summed over worker threads**: `event`, `lock`, `barrier`, `drain`, `observe`, `sched` (see below) |
| `metrics` | object | see below |
| `extra` | object | engine-specific details, not needed by the paper figures (e.g. per-thread phase times) |

P5 parallel `extra` fields (additive, schema remains 1):

| Field | Meaning |
|---|---|
| `cpus` | logical CPU ids used for pinning, one per physical core; empty when unpinned |
| `worker_phase_s` | object of arrays `event`, `lock`, `barrier`, `drain`, `observe`, `sched`, in worker order; each array sums to the corresponding `phase_s` field |
| `lock_stats` | summed orderfree counters: `acquisitions`, `contended` (first try failed), `bsm_retries` (forwarding changed while acquiring both locks) |
| `resorts` | either dynamic schedule re-sorts actually performed between rounds (no unused final re-sort) |
| `chunk`, `resort_period` | resolved dynamic tuning knobs (`chunk=0` resolves to 1; period -1 resolves to ceil(log2 LP count)) |
| `lp_events` | per-LP total handled events in LP-id order; also emitted by serial; a pilot can export these as `lp,events` for static-oracle |

Sticky `dynamic` adds the following fields; `dynamic-claim` and static schedulers omit them.
They remain available with `NOSIG_NO_INSTR` because they count scheduling decisions rather
than sampled timings. Empty runs and zero denominators produce zero.

| Field | Meaning |
|---|---|
| `sticky_slack` | configured finite nonnegative owner-retention slack (default 0.02); included in canonical config/hash for every engine |
| `reassignments` | sticky LPT passes between rounds; equals `resorts`, excludes an unused final pass |
| `moved_lps`, `moved_lps_mean` | total LP ownership changes; mean divides by `reassignments` (includes zero-load LPs in the population, although they never move) |
| `stolen_lps`, `stolen_lps_mean` | entries claimed from another owner's list, including empty LPs; mean divides by completed rounds across all workers |
| `non_owner_events`, `non_owner_event_fraction` | events processed by a worker other than the current owner; fraction divides by total events |

Owners are placement/drain workers, distinct from qubit ownership. Stealing never changes
placement. Period event counts drive sticky LPT; `dynamic-claim` retains last-round loads.
Steal and non-owner event totals depend on worker timing and may vary across identical runs.
Events, counts, window count, and sticky assignments for a fixed input remain invariant.
The default canonical config now includes `engine.sticky_slack`, so config hashes from
older binaries differ even when source configs are unchanged.

Phase clocks run at phase boundaries; sampled waits are separated as described below.
`lock_stats` reports contention independently of sampled timing. Parallel `wall_s` excludes thread creation, pinning and joins;
creation and pinning are charged to `setup_s`. Only the caller (worker zero) measures it.
`extra.delivery_time_reads` records the executed delivery-time diagnostic count in either mode.
With deferred observation in either engine, `metrics.counts.naive_reads` is omitted and both
`fidelity_naive_mean` and `fidelity_naive_n` are null. Naive observation includes
`naive_reads`, compared exactly to serial whenever both sides have it.

`phase_s`: `event` = handling events, excluding lock waits; `lock` = waiting for a pair lock, the
global lock, or a store manager's reply; `barrier` = waiting at the two barriers; `drain` = moving
events from outboxes into LP queues; `observe` = deferred observations and reclaiming pair states;
`sched` = scheduler work. For the parallel engine the six add up to about `threads * wall_s`.

## `metrics`

Two groups, split by what the correctness invariant says about them.

`metrics.counts` (integers). **Identical across engines, stores, schedulers and thread counts
for the same seed.** `scripts/count_invariance.py` compares this whole object, so every count
that the invariant covers goes here and nothing else does.

| Field | Meaning |
|---|---|
| `events_by_type` | object: `contact_step`, `emit`, `photon_arrival`, `cutoff`, `swap_result` -> handled count (includes stale events) |
| `pairs_created` | Werner pairs emitted by satellites |
| `arrivals` | photon halves that reached a station |
| `measured` | qubits consumed by a BBM92 measurement |
| `stored` | halves admitted to memory (memory mode) |
| `discards_no_memory` | halves dropped because no slot was free |
| `discards_cutoff` | halves dropped by a live cutoff timer |
| `discards_swap_failed` | leaf halves dropped after receiving a failed swap result |
| `swaps_attempted`, `swaps_succeeded` | BSM attempts and successes at hubs |
| `delivered_halves` | leaf halves delivered and measured, including pairs still live at run end |
| `delivered_pairs` | finalized pairs with at least one delivered end |
| `delivered_both` | finalized pairs with both ends delivered |
| `finalized_pairs` | observable terminal states finalized and observed exactly once; BSM input ancestors are reclaimed with their terminal state, not separately observed |
| `sifted_bits` | finalized pairs whose recorded measurement bases agree |
| `naive_reads` | first-delivery oracle reads, including pairs not yet finalized. For cross-engine comparison skip this key when either run omits it; compare it when both have it (P3 spec §11). |


`metrics.outcomes` (depend on measurement outcomes; agree across variants only statistically).

| Field | Meaning |
|---|---|
| `sifted_errors`, `qber` | errors among sifted bits; `qber = sifted_errors / sifted_bits` |
| `fidelity_deferred_mean`, `fidelity_deferred_n` | mean oracle fidelity over finalized delivered pairs and their count; mean is null at zero count |
| `fidelity_naive_mean`, `fidelity_naive_n` | first-delivery oracle mean and read count, including live pairs; mean is null at zero count. Historical Serial builds through `3d9dd3e` and `e3ac716` also performed this read in deferred mode |

`metrics.derived`:

| Field | Meaning |
|---|---|
| `events_per_window` | `events * lookahead_ns / sim_time_ns`; useful also for serial output |
| `live_pairs_end` | allocated unreclaimed PairState nodes, including forwarding ancestors |
| `coincidence_rate_hz` | `pairs_created / sim_time_s`, averaged over the entire run |

`extra.events_per_s = events / wall_s`. This wall-clock value is outside `metrics` so that
identical seeds produce byte-identical `metrics` (P3 §9.5). This is a deliberate resolution
of the conflicting `events_per_s` placement in P3 §6; see P3_REPORT.md.
`extra.pending_photon_arrivals` counts queued photon halves at run end, so
`2 * pairs_created = arrivals + pending_photon_arrivals`.
`extra.released_pair_states` counts reclaimed nodes, so
`pairs_created + swaps_succeeded = released_pair_states + live_pairs_end`.

The P3 count and outcome field names above are fixed. Fields may be added without a schema
bump; existing fields may not be renamed or removed. The preliminary `deliveries` field was
never emitted by a simulator and is replaced by the explicit pair/half counters above.

## Exit codes of `nosig`
0 = ran and wrote the line; 1 = runtime error; 2 = bad command line; 3 = variant not implemented.


## P6 additions

`extra.manager_threads` is 0, 1, or the configured shard count; `extra.manager_cpus`
is the manager CPU list (empty when unpinned). Managers are excluded from `threads`.
Pinned runs require workers and managers on separate physical cores, including SMT
siblings. `extra.instrumented` identifies the instrumentation build, and
`extra.queue_header_bytes` reports the per-LP queue-header layout.

`phase_s.lock` and `extra.worker_phase_s.lock` estimate waiting at pair locks or
manager request/reply service, sampling one in 64 acquisitions/requests and scaling
by 64. Sharded per-manager BSM gate waits are included. This is a sampled
estimate, not exact CPU time. It is subtracted from phase-A `event` so the components
remain additive. Manager observation/reclamation occurs only in acknowledged phase-B
flush requests and is charged to the flushing worker's `observe`, including request
overhead. Flush waits are excluded from the event-phase wait sampler. Exactly one
worker flushes each manager in a round; the phase-B barrier joins all flushes.

`extra.window_samples[worker]` holds `{window,events,phase_a_s}` for window indices
0,100,200,...; phase-A seconds include sampled waiting. `NOSIG_NO_INSTR` builds emit
zero phase times and empty window samples, while retaining wall time and counts.
Serial observation time is sampled one in 64 finalized pairs to remove per-pair clocks.

A serial `--pilot` run additionally emits `extra.station_pair_counts`,
`extra.lp_memory_counts`, and `extra.station_measurements`. The last is a dense
array in ground-station index order (NoSig LP id minus the number of satellites).
It counts local BBM92 measurements, including one-sided measurements at the
stopping boundary. Its sum equals `metrics.counts.measured`. See AGENTS.md for
the placement-pilot schema.

The E17 driver uses the schema-1 envelope for all three arms and attaches
`extra.experiment="E17"`, `campaign`, `scenario` (the original NoSig config name),
`arm` (`dynamic`, `frozen` or `sequence`), `purpose` (`timing` or `accuracy`),
`rep` (one-based, null for NoSig pilots), and the logical CPU IDs in
`extra.cpu_budget`. `suite_workers` and `suite_reps` identify the requested
matrix for analysis and resume. Each NoSig arm has one serial accuracy pilot per scenario.
The timing rows for NoSig omit pilot counters. For the native arm, endpoint
measurements use the same station index convention and sum to its own
`extra.delivered_halves`. Native pair callbacks and fidelity are reported in
`extra`; their protocol definitions differ from the NoSig invariant counts
and density-matrix observation.

Manager stores also report `extra.allocated_pair_states`, the capacity of their
allocator slabs including free nodes. This is distinct from live states at run end.
The sampled `lock` span includes acquisition/request service overhead and clock
latency, so it should be interpreted with `lock_stats` rather than as pure contention.
Worker-side routing and request preparation remain in `event`.

P6 review additions (additive, schema remains 1):

| Field | Type | Meaning |
|---|---|---|
| `extra.manager_bsm_local` | uint | BSM requests with both roots on one manager, executed by that manager without a reservation or handover; central BSMs are all local |
| `extra.manager_bsm_cross` | uint | BSM requests spanning two managers, using ordered per-manager gates, reservation and tree handover; sum with local equals `swaps_succeeded` for manager stores |
| `extra.placement_setup_s` | number | elapsed parallel-engine construction, including scheduler construction (pilot reading, LPT and static-SA), per-LP queue and worker-array allocation; excluded from `wall_s`, included in `setup_s`. A conservative upper bound on placement alone; thread startup/pinning is excluded |
| `extra.sim_time_override_s` | number | experiment-driver-only explicit `--sim-time` horizon, when supplied; pilots use the same horizon and resume keys distinguish overridden runs |

For manager stores, cross-shard BSM fraction is
`manager_bsm_cross / (manager_bsm_local + manager_bsm_cross)` when the denominator
is nonzero. Pair placement hashes the hub LP in memory mode, the first station LP
in direct mode; callers without a station hint retain uid hashing.

The companion performance review adds the following diagnostic fields when integrated:

| Field | Meaning |
|---|---|
| `extra.wait_samples[worker]` | orderfree sampler `{calls,samples,unclamped_s}`: acquisitions offered to the sampler, timed samples, and their scaled seconds before bounding by phase-A time |
| `extra.wait_unclamped_s[worker]` | sampled store wait before limiting it to that worker's phase-A duration |
| `extra.window_samples[worker][i].active_lps` | LPs with at least one event in the sampled round |
| `extra.round_stats.events_mean`, `.events_min`, `.events_max` | total events per completed round (mean/minimum/maximum) |
| `extra.round_stats.active_lps_mean` | mean number of nonempty LPs per round |
| `extra.round_stats.lp_visits`, `.empty_lp_visits` | round count times LP count, and that count minus summed active LPs (conceptual visits, including dynamic scheduling) |
| `extra.round_stats.max_mean_worker_events` | sum of each round's maximum worker event count, divided by total events/worker count |
| `extra.round_stats.max_mean_worker_phase_a` | sum of round-maximum phase-A times divided by summed worker phase-A time/worker count |
| `extra.round_stats.max_lp_event_fraction` | sum of the largest single-LP event count in each round divided by total events |
| `extra.profile[worker]` | optional `NOSIG_PERF_PROFILE` development diagnostics: named inclusive spans (`queue_push/pop/peek`, `radix_push/pop/peek`, `outbox`, `allocate`, `release`, `lock`, `lock_live`, `local_op`, `merge`, `create`, `apply`, `bsm`), each `{calls,samples,inclusive_s}`; spans can nest and must not be added as disjoint phases |

That sampler chooses one independent random position per block of 64 calls using a
private instrumentation stream. It consumes no model RNG draws. Disabled
instrumentation emits zero waits and no round diagnostics. Sampled spans include
service/acquisition and clock overhead; they are not pure contention measurements.

The experiment driver also attaches these source/configuration metadata fields:

| Field | Meaning |
|---|---|
| `extra.experiment`, `.variant`, `.rep` | experiment id, `engine/store/scheduler/observation` key, and one-based repetition |
| `extra.physical_cores`, `.cpu_model` | host core count and CPU model reported by the driver |
| `extra.config_source_sha256` | SHA-256 of the input config file's original bytes; canonical post-default/override identity is top-level `config_hash` |
| `extra.num_satellites`, `.num_stations`, `.source_rate_hz` | population/rate metadata computed from the source config with driver fallback values |
| `extra.sim_time_s_config` | source-config horizon before an explicit driver `--sim-time` override; the actual horizon is top-level `sim_time_s` |
| `extra.cutoff_ms` | source-config cutoff, null when absent from that file |
| `extra.trace_dir` | retained trace directory, when tracing; repository-relative when possible, otherwise absolute |

Parallel-engine performance fields in `extra` (added with the per-LP radix queues, schema remains 1):
`queue_kind`: `binary` or `lp-radix`; `queue_header_bytes` includes configured padding.
Development flags `NOSIG_PERF_BINARY_QUEUE` and `NOSIG_PERF_RADIX_QUEUE` force a representation
for controlled comparisons. `wait_unclamped_s`: one raw store-wait estimate per worker before the
additive `phase_s.lock` cap. Orderfree `wait_samples` has one object per worker with `calls`,
`samples`, and `unclamped_s`. A private instrumentation stream selects one randomized position
per 64-call block; the last partial block can have zero or one sample. Model RNGs are not used.
Estimates scale sampled durations by 64 and include acquisition and clock overhead.
Uninstrumented builds report zero sample calls/counts/seconds; `instrumented=false` identifies
unavailable timing. `round_stats` (instrumented builds): `events_mean`, `events_min`,
`events_max`, `active_lps_mean`, `lp_visits`, `empty_lp_visits`, `max_mean_worker_events`,
`max_mean_worker_phase_a`, and `max_lp_event_fraction`. Imbalance ratios divide summed per-round
maxima by summed per-round means, weighting by events/time. `max_lp_event_fraction` is the sum of
per-round maximum LP events / total events. `window_samples[w][i].active_lps` counts LPs that
handled at least one event in that sampled window. `profile` exists only with
`NOSIG_PERF_PROFILE`; entries contain `calls`, `samples`, and inclusive sampled `inclusive_s`.
Nested spans are not additive phase accounting. Production `sched` is the barrier-B serial
section; dynamic claim time is part of `event`, and minimum scanning is `drain`.
