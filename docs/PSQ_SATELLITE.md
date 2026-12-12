# Parallel SeQUeNCe: frozen C144 satellite approximation

This is a rebuttal diagnostic against **SeQUeNCe-Parallel
`c976ce809b46b045e747ace68e8bca96783088db`**, using its native
`ParallelRouterNetTopo`, MPI conservative timeline, resource reservation and
entanglement protocols, and **C++ KET quantum manager**. It is an approximation
of the same initial station geometry, slant ranges, losses and station budgets.
It does not execute the same stochastic event model as NoSig. Absolute wall-time
ratios must not be presented as a matched-workload simulator speedup.

No upstream source is changed. The existing `nosig-p9` installation is reused
read-only locally. The runner checks the checkout revision, absence of tracked
modifications, and byte equality between installed Python modules and checkout
sources. Run logs, generated snapshots, hashes and per-rank counters are retained
under `logs/sequence-snapshot/`. Nothing is written to `paper/` or `results/raw/`.

## Exact input export and freezing

`tools/snapshot.cpp` / `build/nosig-snapshot CONFIG SEED` uses NoSig's actual
configuration parser (all defaults), ground placement, contact plan, RNG, and
fiber-delay calculation. It repeats the t=0 Fisher-Yates pairing in
`src/model/satellite_lp.cpp:37` in the same RNG draw order. Integration tests
compare the exported station-pair set to a real serial `--pilot` run for both
modes and seeds 1 and 7. Every visible contact, including contacts not selected
for a source chain, is retained in the manifest. The active chain list retains
satellite identity, both endpoint identities, each eta and slant range, and
`R * eta_a * eta_b`.

`ContactPlan::setup` uses `1 + (end_ns - 1) / step_ns`
(`src/model/contact_plan.cpp:76`), and samples geometry at `step * step_ns`
(`src/model/contact_plan.cpp:114`). `SatelliteLP` changes its source chains only
on ContactStep. Thus **step >= horizon freezes both geometry and pairing at
t=0**, not just visibility. The new `configs/rebuttal/S_{memory,direct}_frozen.json`
retain the original 10 s horizon and every original scenario parameter; the
only changes are the scenario name and `contact.step_s=10` (memory) or
`contact.step_s=100` (direct). The source-config horizon remains 10 s.
Overrides <=10 s for memory or <=100 s for direct remain frozen. Longer
overrides require increasing the corresponding contact step.

Seed 1, C144: all 144 constellation positions and 20 station positions are
retained. There are 29 visible satellite/station contacts. Memory mode selects
7 elementary source chains from satellites 3, 28, 46, 73, 90; direct mode selects
9 from 3, 28, 46, 73, 88, 90, 110, 121. Inactive satellites have no native BSM
node because they do not serve a selected station pair at t=0; their identities
and population remain in the manifest. NoSig still processes their initial
ContactStep events. This removes no active source, station or configured memory.

## Mapping decisions

1. **Stations and capacity.** All 20 stations become native `QuantumRouter`s.
   Memory C144 retains **16,384 slots at every station**, including idle stations.
   Native resource reservations share that physical budget; a two-hop request
   reserves twice its endpoint memory count at the hub. For overlapping
   requests, each request receives the largest uniform share permitted by the
   station's weighted request incidence. At seed 1, the two consuming paths are
   `gs_1 -> gs_4 -> gs_3` (8,192 memories per leaf; satellite 3) and
   `gs_6 -> gs_5 -> gs_8` (5,461 per leaf; satellite 73). The three lone branches
   are also reserved and generate link attempts, but hold successful states
   until native expiration rather than counting them as two-hop deliveries.
   Direct mode retains the config's default 16 memories per station as native
   entanglement-generation staging capacity; **NoSig direct mode has no memory
   capacity bottleneck**. This is a significant direct-mode mismatch.
2. **Satellites.** Each selected station pair receives a separate native BSM
   middle node, named `sat_<id>_chain_<i>`. Native BSM nodes have exactly two
   endpoints, so a satellite serving two pairs becomes two logical BSM nodes.
   This preserves every chain, rather than dropping one. NoSig creates a Werner
   pair *at the satellite*, then sends its halves **down** independently. Native
   Barrett-Kok creates remote memory entanglement by exciting *ground* memories,
   transmitting photons **up** to the middle, and requiring two heralding rounds.
   Source direction, handshake, loss trials, occupation and event workload differ.
   The newer single-heralded protocol is not an eligible MPI replacement: it
   requires Bell-diagonal formalism and directly dereferences the remote memory
   object; the parallel client supports KET/density managers, not Bell-diagonal.
3. **Quantum channels.** Each uplink surrogate has physical distance equal to
   the corresponding NoSig t=0 slant range `d` in meters. Set attenuation in
   dB/m to `-10 log10(eta)/d`, giving native transmission
   `10^(-attenuation*d/10) = eta`. Eta already combines diffraction, atmosphere,
   receiver detector efficiency and optional fixed extra loss. Native memory
   emission efficiency and BSM detector efficiency are set to **1**, avoiding
   duplicate loss factors. Native BSM heralding probabilities are retained.
   Set the native channel's public `light_speed` to `299792458 / 1e12` m/ps before
   initialization; leaving its default fiber speed would incorrectly lengthen
   the slant-range flight time. After native initialization, set quantum delay
   to NoSig's exact ns-rounded time converted to ps. This also keeps the two
   asymmetric flight times on the native 1 GHz emission grid; unrounded ps
   differences trigger Barrett-Kok's emission-time assertion. No photon delay
   or classical delay differs from the corresponding NoSig snapshot delay.
4. **Classical channels.** All station/station directed channels use NoSig's
   actual great-circle fiber delay `round(distance*n_fiber/c)` in ns, converted
   to ps exactly. Native `distance` is set to 0 for these explicitly delayed
   channels; the `delay` field is authoritative. Both directions between each
   BSM and its two routers use the corresponding slant-range flight time.
   These heralding links are extra traffic required by the native protocol.
   NoSig only sends fiber swap-result messages, with no generation handshake.
5. **Source rate.** Preserve R=1e9 Hz as memory excitation and quantum-channel
   time-bin frequency, and retain every per-chain coincidence rate in the
   manifest. Native excitation frequency is an upper bound **per memory**, not
   a Poisson satellite source brightness. Attempts are limited by reservation,
   channel serialization, memory availability and heralding latency. We do not
   claim that this produces NoSig's Poisson coincidence process. We neither
   emit 1e9 failed-photon events/s in NoSig nor replace native generation with
   NoSig's successful-coincidence shortcut.
6. **Memory physics.** Set native `coherence_time=T2=1 s` and
   `cutoff_ratio=(50 ms)/T2=0.05`. Native expiration therefore occurs 50 ms after
   memory initialization/excitation. NoSig starts its 50 ms timer on photon
   arrival, so the reference points differ. Native KET Barrett-Kok does not
   invoke Bell-diagonal continuous decoherence; **setting coherence_time alone
   does not reproduce NoSig's lazy depolarizing T2 channel**. The adapter fails
   explicitly if `cutoff <= 0` or `cutoff > T2` (when T2 is enabled), rather than
   silently changing those parameters. The documented C144 values are supported.
7. **Fidelity and swapping.** Set `raw_fidelity=F0=0.98` on memories *and* their
   photon encoding dictionaries. Updating only the memory field would leave
   native photons at the constructor's default 0.85. Set native hub swapping
   success probability to NoSig's 0.5, with no additional degradation factor
   (`degradation=1`). Native reported swapped fidelity is `f1*f2`; it is not
   NoSig's density-matrix terminal oracle fidelity. The application threshold
   is 0.5, admitting these states without adding purification demand. All native
   reservation, generation, swapping and correction messages remain enabled.
8. **Requests, duplicate links and measurements.** Consuming memory-mode
   reservations are leaf/hub/leaf paths on the same satellite. NoSig additionally
   mixes arriving states from different satellites at a shared hub and chooses
   the oldest available distinct partner; native reservations instead bind
   fixed memory subsets and paths. The default native neighbor-to-middle map
   retains only one middle for duplicate station pairs. A worker-only wrapper
   temporarily selects each reservation's correct middle when the native stack
   creates its rules. The native rules, generation and MPI transport execute
   unchanged. The adapter passes the snapshot path's next hop to native
   `StaticRoutingProtocol.push` for reservation requests. This preserves the
   intended hub where native shortest-path routing would pick a different one.
   Replies retain the native reservation's reverse route. Both endpoints of a consuming request perform a Z/X measurement
   with equal basis probability and e_det=0.01 local outcome flips, then release
   their memory. Protocol-reported delivered fidelity is sampled before
   consumption. Lone branches expire and are not labeled delivered.
9. **Start and stop.** All requests are sent at native t=0. Their requested
   service start is the largest path's fiber round trip plus one safe lookahead,
   so reservation approval can reach the initiator before the start event.
   This is 0.031045489 s in memory mode at seed 1. NoSig starts emission at t=0.
   Both loops stop at the requested horizon; in-flight traffic and pending
   deliveries at the boundary are not forced to complete.
10. **Partitioning and resources.** Use the native JSON `group` field, one
    group per MPI process. Station IDs and middle-node IDs are each assigned round-robin
    across groups, so both counts differ by at most one between groups. This
    spreads the two active memory hubs across processes rather than placing
    both in the first contiguous block. `--partition contiguous` retains the
    linear-example style equal-count block assignment as a control. There is no invented migration API, no
    single-rank emulation, and no disabling of cross-rank shared-state calls.
    Count balance still does not promise perfect event-load balance for this
    sparse t=0 constellation; full per-rank event/time data are retained. The C++ manager uses an additional OS process and
    per-client threads; MPI count is not the total host thread budget. At MPI=1
    states may stay in the intended local-client fast path. Record MPI=16 on a
    16-core host as 16 simulation processes **plus** the native manager process.
11. **Channel booking adapter (performance disclosure).** With 16,384 slots,
    profiling found native `QuantumChannel.schedule_transmit` repeatedly scanning
    its occupied-bin list (`sequence/components/optical_channel.py:239-247`).
    The default `--calendar interval` uses
    `scripts/sequence_channel_calendar.py` to return the **same earliest free
    time bin**, with occupied integer intervals. Native time-bin conversions,
    heap insertion/pop, photon transmission, loss, RNG, protocols and quantum
    operations remain in use. This benefits the external reference at large
    memory budgets; it does not reduce station capacity or pending attempts.
    Report this adapter optimization alongside any timing. `--calendar native`
    restores the upstream lookup for reproducibility. Both the snapshot hash
    and each result row identify the choice. A 20,000-operation booking/release
    test covers nonmonotone reservation times, and both calendars pass a native
    two-rank lossless swapping/measurement smoke test. That small correctness
    fixture has a longer cutoff and four memories per station; it is **never**
    used as a production timing or result row.
12. **Native RNG streams (mapping version 2).** Give router nodes seed
    `global_seed + NoSig_LP_id` and virtual BSM nodes seed
    `global_seed + num_satellites + num_stations + chain_list_index`. These are
    disjoint ranges; a regression check enforces unique node seeds at every
    exported process count through 16. Native node generators retain their own
    algorithms and draw patterns; these seeds do not reproduce NoSig's xoshiro
    streams. An early mapping could reuse a router seed for a BSM. All earlier
    mapping-v1 measurements are kept as controls, and the main native cases
    were rerun with the corrected mapping. Mapping version is included in the
    snapshot and result metadata, and the summary script groups versions separately.

## Feature-gap table

Pointers below are paths and line numbers in the **pinned upstream checkout**,
not claims about every future SeQUeNCe version or what could be implemented by
writing a new model. “Not supported” means absent from this native parallel
router workload path; the general simulation framework is extensible.

| Satellite-workload requirement | Status in this comparison | Upstream source evidence |
|---|---|---|
| Time-varying slant, eta and 1 s contact handover | **Not supported** by native static topology; both simulations use t=0 frozen contacts | `sequence/components/optical_channel.py:105-115` stores distance and calculates delay/loss in `init`; `sequence/topology/router_net_topo.py:182-221` builds static forwarding tables |
| Satellite creates entangled pair and sends both halves down | **Approximated** by ground-memory excitation toward middle BSM; two heralding rounds | `sequence/entanglement_management/generation/barret_kok.py:19-23,72-108,140-172`; `sequence/topology/router_net_topo.py:102-110` unpacks exactly two router endpoints |
| Diffraction + atmosphere + detector loss at t=0 | **Approximated** as one fixed exponential attenuation with exactly matching eta | `sequence/components/optical_channel.py:114-115,171-187`; `sequence/components/bsm.py:495-517` has additional native detection/loss trials |
| Free-space flight time at vacuum c | **Supported** by the channel's public light_speed parameter; adapter supplies vacuum c | `sequence/components/optical_channel.py:90,105,114` |
| Classical ground fiber delays | **Supported** via explicit ps delay, overriding default fiber approximation and 10 us offset | `sequence/components/optical_channel.py:270-284,317-320` |
| Lookahead bound from physical propagation | **Supported** as user-supplied constant; adapter uses the minimum of all native static channel delays (including native classical traffic in direct mode) | `parallel/src/p_timeline.py:29-50,109-125`; native lookahead is assigned once and used to form synchronization windows |
| Orbit-dependent or dynamically recomputed lookahead | **Not supported** by this native constant-lookahead execution; also not claimed by NoSig, which uses a conservative altitude/fiber lower bound | `parallel/src/p_timeline.py:48,111` |
| MPI partitioning, distributed event exchange, shared C++ quantum state | **Supported**, all enabled | `parallel/src/p_router_net_topo.py:9-48`; `parallel/src/p_timeline.py:87-125`; `parallel/cpp_server/src/main.cpp:3-14`; `parallel/src/quantum_manager_client.py:43-61,113-150` |
| Moving LP-to-process assignment or load rebalancing during simulation | **Not supported** by the native topology loader's static group ownership | `parallel/src/p_router_net_topo.py:22-48`; `parallel/src/p_timeline.py:128-136` registers a fixed foreign-entity/process map |
| One satellite serves two station pairs; parallel satellites serve same pair | **Approximated** by one BSM per source chain and per-reservation middle binding; preserve all chains | `sequence/topology/router_net_topo.py:102-110`; `sequence/topology/node.py:389-396` uses a single middle per neighbor; `sequence/network_management/reservation.py:497-517` binds middle into generation rules |
| Poisson successful coincidence rate R*eta_a*eta_b | **Not supported** by the native heralded memory-generation model; R and eta preserved separately, no claim of matched rate | `sequence/components/memory.py:246-290` excitation and next-excitation time; `sequence/entanglement_management/generation/generation_base.py:120-138`; `generation/barret_kok.py:72-92` retries/rounds |
| Finite physical memory budget | **Supported**, full 16,384/station for memory mode, shared across reservations | `sequence/topology/node.py:310-335`; `sequence/network_management/reservation.py:448-471` counts endpoint/intermediate memories |
| Fixed 50 ms memory cutoff after arrival | **Approximated** with native cutoff_ratio*T2 expiration after memory initialization instead of photon arrival | `sequence/components/memory.py:350-352,398-407` |
| Continuous depolarizing memory decoherence T2=1 s | **Not supported** by the native KET Barrett-Kok path; BDS-only implementation exists separately | `sequence/components/memory.py:354-395`; `sequence/entanglement_management/generation/single_heralded.py:30-31,74-85`; `parallel/src/quantum_manager_client.py:56-61` |
| Swap-ASAP hub between two distinct leaves | **Approximated** by native two-hop resource reservation/swapping; fixed per-path memory subsets, not global oldest/different-partner policy | `sequence/network_management/reservation.py:248-272,535-565`; `sequence/entanglement_management/swapping.py:146-217` |
| Preserve the selected snapshot hub when a shorter native route exists | **Supported** using the native explicit-next-hop input for the reservation; the adapter supplies the next hop per request | `sequence/network_management/routing.py:71-97`; `scripts/sequence_snapshot_worker.py` (`configure_router`) |
| Swap success probability 0.5 | **Supported** by native protocol setter and Bernoulli trial | `sequence/network_management/reservation.py:603-609`; `sequence/entanglement_management/swapping.py:162,199-217` |
| Werner source fidelity F0 and terminal fidelity | **Approximated** by native raw fidelity/noisy-state ensemble and protocol metadata; no native KET T2 equivalence | `sequence/components/bsm.py:486-493`; `sequence/entanglement_management/generation/barret_kok.py:226-230`; `sequence/entanglement_management/swapping.py:205-217` |
| Immediate direct-mode BBM92 consumption without memory reservation | **Approximated** by native entanglement request followed by application measurements; native staging capacity and heralding overhead remain | `sequence/app/request_app.py:119-150`; `sequence/topology/node.py:426-442` |
| Equal event/delivery counts for identical seeds across NoSig and this reference | **Not supported / not expected**: different protocols, RNGs, granularity and cutoff clocks; this is not a NoSig engine variant | `parallel/src/p_timeline.py:115-123` counts executed native callbacks; `sequence/components/memory.py:246-290` and `generation/barret_kok.py:72-92` define a different event process |
| End-station service load | **Supported** as a count of local terminal measurements in each simulator. The load distribution is undefined when no station measures. | NoSig `src/model/station_lp.cpp:51-56,80-95`; native application hook in `sequence/app/request_app.py`, E17 adapter `scripts/sequence_snapshot_worker.py` (`SnapshotApp.get_memory`) |

## E17 three-arm comparison

Use `scripts/run_psq_vs_nosig.sh` to compare the normal NoSig contact plan,
the native t=0 snapshot and a frozen NoSig control on one host, seed and
horizon. The driver writes a generated frozen config per scenario. Its contact
step equals the chosen horizon and all other physical settings come from the
normal config. Dynamic NoSig runs Serial and orderfree/dynamic from 1 to the
requested physical-core limit. The frozen control runs Serial and at the
highest selected core count. Use a horizon greater than 1 s to let the normal
config handle a second contact sample.

Each run selects its CPUs from the process's inherited affinity. NoSig workers
and MPI ranks use one logical CPU per physical core. The native C++ manager
shares the same mask as its MPI ranks, including at one core. A separate NoSig
serial pilot supplies the station measurements and source coincidences used
for accuracy. The E17 timings come from the ordinary NoSig binary and native
worker. The two sets of event rates use their own event definitions.

`make psq-compare` reads the three arm files under `results/raw/e17/` and writes
`PSQ_COMPARE.md`, `PSQ_FEATURES.md` and `numbers_psq.tex` to
`paper_figs/rebuttal/`. Override `PSQ_INPUT` and `OUT` for validation or pass
`PSQ_ARGS='--host HOST --campaign ID'` to select an appended campaign. The local
validation uses JSONL under `/tmp` and labels subsecond tables and macros as
pipeline validation. A repetition interrupted after writing successful rows can
be retried with the same driver arguments and `--resume`. The older
snapshot-only tables below document the preceding experiment.

The frozen control measures the effect of suppressing geometry and assignment
updates inside the same NoSig model. The native snapshot also changes source,
cutoff, swapping and delivery semantics. The control cannot assign the
cross-simulator difference to missing dynamics alone.

## Result fields and validation

`scripts/run_sequence_snapshot.sh` writes one append-only JSON line per successful
run using the NoSig schema-1 **envelope**, following the existing P9 external
reference convention. Failed attempts never become fabricated successful rows:
`--keep-going` records errors and log paths in an adjacent `.failures.jsonl`
file and proceeds to the remaining cases, returning nonzero if any failed.
`engine="sequence-parallel"`, `threads=MPI size`,
`store="cpp"`, `sched="mpi-groups"`, `obs="protocol-metadata"`.
`wall_s` is the maximum per-rank elapsed `tl.run()` duration, excluding setup,
MPI launch/imports, and teardown; `setup_s` includes topology construction,
parameterization, request creation and native initialization. Separate
`extra.end_to_end_s` includes MPI launch, imports, setup and disconnect.
`events` sums native `run_counter` over ranks; `windows` is the maximum native
sync count, rather than its sum over processes. Full rank counters are retained.
Native `run_counter` skips invalidated events; NoSig counts stale cutoff events
that reach its handlers. Event counts therefore have different definitions as
well as different physical/protocol granularity.

NoSig invariant counts and oracle outcomes are intentionally empty for the
external model. `extra.delivered_pairs` counts *initiator-side consumption*
once per native end-to-end entanglement notification; `delivered_halves` counts
both local endpoint consumptions, which may differ at the stopping boundary.
`extra.fidelity_protocol_mean` is the native protocol's fidelity metadata at
initiator consumption, null if no pairs were consumed. It is **not** an oracle
fidelity or a QBER estimate. NoSig direct mode's `delivered_pairs` is zero by
design; use `pairs_created`, `measured`, `finalized_pairs`, and `sifted_bits` to
describe its direct traffic rather than treating zero as zero entanglement.

`extra.snapshot_sha256` identifies the canonical complete generated topology,
including partition, horizon, seed, and mapping version, excluding only the
ephemeral TCP port. `extra.snapshot_file_sha256` hashes the exact retained file
bytes including the port. Top-level `config_hash` is FNV-1a of the canonical
snapshot SHA-256 string, **not NoSig's canonical config hash**.
`extra.source_config_hash` is the NoSig exporter's canonical source-config hash
before the runner horizon override. The file, adapter, manager binary, source
revision, source config and rank logs all have recorded provenance. Dirty runs
are marked dirty as requested for this uncommitted task. Phase timing fields
are empty because native timers do not match NoSig's phase definitions.

Validation commands:

```sh
NOSIG_BUILD_JOBS=4 scripts/build.sh release
ctest --test-dir build --output-on-failure
python3 tests/test_sequence_snapshot.py
SEQUENCE_MPI_TESTS=1 python3 tests/test_sequence_snapshot.py
python3 scripts/sequence_snapshot.py configs/S_memory.json --out /tmp/C144-memory-snapshot.json
python3 scripts/sequence_snapshot.py configs/S_direct.json --out /tmp/C144-direct-snapshot.json
```

The new integration checks cover actual NoSig t=0 pairing (two seeds, two
modes), transmission identities, shared station budgets, and frozen NoSig count
invariance across serial plus 1/2/4 parallel threads. Native MPI validation covers 1, 2 and 4 processes on the local host;
static export tests also cover native group balance and seed uniqueness
through 16 processes. Local measurements and retained controls are listed below.

## Local measurements and final-host commands

Measurements are development diagnostics on the local six-physical-core host,
not formal paper measurements. Final host runs should use the lead-reviewed,
committed revision and a rebuilt NoSig binary; local records are intentionally
marked dirty because this task leaves changes uncommitted. The native C144 memory comparison uses 0.1 simulated
seconds (**1% of the original 10 s horizon**). Direct mode uses 100 simulated
seconds (**1000% = 10 times the original horizon**) because the full original
10 s direct run takes only about 8 s at one process. Both retain the original
population, source rate, station memories, cutoff and physical geometry. The
longer direct contact step keeps the extended comparison frozen. Timing tables
come from completed result rows, not extrapolation. The original 10 s direct
runs and 0.1 s smoke runs are retained as separate controls.


The final implementation is snapshot mapping **v2**, with disjoint native node
seeds, balanced round-robin native groups, the interval channel calendar and
C++ KET manager. Native rows below are one local validation run per case; NoSig
rows are medians of three runs, all at global seed 1. NoSig parallel workers are
pinned; its serial baseline and native MPI ranks are unpinned. Native BLAS/OMP
thread counts are one. The host is an AMD Ryzen 5 8600G, six physical cores
(12 SMT contexts); no GPU is used. Runtime versions: Python 3.12.16, NumPy 1.26.4,
SciPy 1.14.1, QuTiP 5.3.1, mpi4py 4.1.2, MPICH 5.0.2. Exact build and machine
metadata are in `results/machine/yiting-psq-satellite-local-20261208.json`.

| Mode | Horizon (s) | Engine | MPI / threads | Partition / calendar | n | Median wall (s) | Events | Delivered pairs | NoSig finalized pairs |
|---|---:|---|---:|---|---:|---:|---|---|---|
| direct | 100.0 | parallel | 1 | dynamic / n/a | 3 | 2.829350 | 32456842 | 0 | 10818711 |
| direct | 100.0 | parallel | 2 | dynamic / n/a | 3 | 2.003609 | 32456842 | 0 | 10818711 |
| direct | 100.0 | parallel | 4 | dynamic / n/a | 3 | 1.146336 | 32456842 | 0 | 10818711 |
| direct | 100.0 | sequence-parallel | 1 | round-robin / interval / v2 | 1 | 83.038868 | 4297414 | 1 | — |
| direct | 100.0 | sequence-parallel | 2 | round-robin / interval / v2 | 1 | 119.588823 | 4297638 | 3 | — |
| direct | 100.0 | sequence-parallel | 4 | round-robin / interval / v2 | 1 | 105.360962 | 4297449 | 0 | — |
| direct | 100.0 | serial | 1 | none / n/a | 3 | 2.564162 | 32456842 | 0 | 10818711 |
| memory | 0.1 | parallel | 1 | dynamic / n/a | 3 | 0.006674 | 41782 | 1349 | 5103 |
| memory | 0.1 | parallel | 2 | dynamic / n/a | 3 | 0.005037 | 41782 | 1349 | 5103 |
| memory | 0.1 | parallel | 4 | dynamic / n/a | 3 | 0.004190 | 41782 | 1349 | 5103 |
| memory | 0.1 | sequence-parallel | 1 | round-robin / interval / v2 | 1 | 229.509367 | 1871693 | 0 | — |
| memory | 0.1 | sequence-parallel | 2 | round-robin / interval / v2 | 1 | 185.941417 | 1871616 | 0 | — |
| memory | 0.1 | sequence-parallel | 4 | round-robin / interval / v2 | 1 | 154.570819 | 1871674 | 0 | — |
| memory | 0.1 | serial | 1 | none / n/a | 3 | 0.006531 | 41782 | 1349 | 5103 |

For memory mode, NoSig terminal deferred fidelity is 0.918983768651357 over
1,349 delivered pairs; native fidelity is null because no end-to-end pair was
consumed. For direct mode, native protocol fidelity is 0.98 when a pair is
consumed (MPI 1 and 2), and null at MPI 4. NoSig direct mode reports zero in the
`delivered_pairs` field by definition; **10,818,711 finalized BBM92 pairs** is
the applicable direct traffic count. Its oracle-delivery fidelity is null.
These different definitions and physical/protocol models prohibit interpreting
the wall-time ratio or fidelity difference as a matched-workload speedup or
accuracy comparison. Loop times combine event granularity, protocol, Python/C++
execution and manager architecture, rather than isolating state-ordering cost.

Retained evidence:

- Final native runs: `results/analysis/psq-satellite-local-20261208.jsonl` (6 rows).
- Matching NoSig runs: `results/analysis/nosig-satellite-local-20261208.jsonl`
  (24 rows). Event counts, every `metrics.counts` field, config hashes and
  parallel-window counts match exactly across NoSig variants/repeats.
- Generated summary: `results/analysis/psq-satellite-local-summary-20261208.json`.
- Mapping-v1/native-calendar/short-horizon controls: 19 native rows in
  `psq-satellite-local-controls-20261208.jsonl`, and 12 NoSig direct-10s rows in
  `nosig-satellite-local-controls-20261208.jsonl`; both are in `results/analysis/`.
  The original direct-10s frozen config is archived alongside them as
  `S_direct_frozen10_control-20261208.json`. These controls are kept separate
  from final mapping-v2 measurements.
- One earlier contiguous-group, mapping-v1, diagnostic memory MPI=2 attempt
  terminated with signal 11 (return code 139) before final counters. Its
  failure record and log are `psq-satellite-local-20261208.failures.jsonl` and
  `psq-satellite-contiguous-segfault-20261208.txt`. Root cause is undetermined.
  No successful timing was assigned to it. All final v2/default cases passed
  with periodic stack dumps disabled.

Regenerate the main table without mixing controls or mapping versions:

```sh
python3 analysis/summarize_psq_satellite.py \
  results/analysis/psq-satellite-local-20261208.jsonl \
  results/analysis/nosig-satellite-local-20261208.jsonl
```

On an idle 16-core host, from the reviewed worktree (first set up the pinned
environment if it is not available), use:

```sh
scripts/build.sh release
scripts/setup_sequence.sh
python3 tests/test_sequence_snapshot.py
for mode in memory direct; do
  sim_horizon=0.1
  if [ "$mode" = direct ]; then sim_horizon=100; fi
  scripts/run_sequence_snapshot.sh \
    --config "configs/rebuttal/S_${mode}_frozen.json" \
    --procs "1 2 4 8 16" --reps 5 --sim-time "$sim_horizon" \
    --partition round-robin --calendar interval --keep-going \
    --out "results/analysis/psq-satellite-${mode}-host.jsonl"
  for rep in 1 2 3 4 5; do
    build/nosig --config "configs/rebuttal/S_${mode}_frozen.json" \
      --engine serial --store serial --seed 1 --sim-time "$sim_horizon" \
      --out "results/analysis/nosig-satellite-${mode}-host.jsonl"
    for threads in 1 2 4 8 16; do
      build/nosig --config "configs/rebuttal/S_${mode}_frozen.json" \
        --engine parallel --store orderfree --sched dynamic \
        --threads "$threads" --seed 1 --sim-time "$sim_horizon" \
        --out "results/analysis/nosig-satellite-${mode}-host.jsonl"
    done
  done
done
```

These commands repeat a fixed seed-1 snapshot. Distinct seeds change satellite
pairings and must be exported and passed explicitly to both simulators; do not
mix those with repeated timing of one fixed snapshot. The final-host comparison must state the native manager's
extra process/thread resource budget. The 16-process run is allowed to expose
its natural manager contention; do not replace it with a Python manager or
disable native shared-state communication.
