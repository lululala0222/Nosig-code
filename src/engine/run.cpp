#include "engine/run.hpp"
#include <chrono>
#include <memory>
#include <fstream>
#include <stdexcept>
#include "engine/serial_engine.hpp"
#include "engine/parallel_engine.hpp"
#include "model/world.hpp"
#include "model/trace.hpp"
#include "store/serial_store.hpp"
#include "store/manager_store.hpp"
#include "store/globallock_store.hpp"
#include "engine/affinity.hpp"
namespace nosig {
RunResult run_simulation(const Options& opt, const Config& c) {
  const auto start = std::chrono::steady_clock::now();
  validate(c);
  const auto plan = ContactPlan::make(c, opt.seed);
  const StoreParams params{c.station.t2_s, opt.obs == ObsMode::Naive};
  const auto metrics = [&](const auto& counters, const PairStore& store, RunResult& run) {
    auto result = aggregate_metrics(counters, store.totals(), run.events, plan.lookahead_ns(),
                                    plan.sim_time_ns(), store.live_pairs());
    run.extra["delivery_time_reads"] = result["counts"]["naive_reads"];
    if (!params.naive_obs) {
      result["counts"].erase("naive_reads");
      result["outcomes"]["fidelity_naive_mean"] = nullptr;
      result["outcomes"]["fidelity_naive_n"] = nullptr;
    }
    return result;
  };
  if (opt.engine == EngineKind::Parallel) {
    if (!opt.trace_dir.empty()) throw std::invalid_argument("parallel engine does not support trace");
    if (opt.sched==SchedKind::StaticSa) {
      std::ifstream input(opt.oracle_load+".sa.json"); nlohmann::json pilot;
      if (!input || !(input>>pilot)) throw std::invalid_argument("static-sa requires a readable pilot sidecar");
      if (pilot.at("config_hash").get<std::string>()!=config_hash(c) || pilot.at("seed").get<std::uint64_t>()!=opt.seed)
        throw std::invalid_argument("static-sa pilot config hash/seed does not match this run");
    }
    const int managers = opt.store==StoreKind::Central ? 1 : opt.store==StoreKind::Sharded ? (c.engine.shards ? c.engine.shards : 4) : 0;
    std::vector<int> manager_cpus;
    if (opt.pin && managers) {
      const auto cores=physical_cpus();
      if (opt.threads+managers > static_cast<int>(cores.size()))
        throw std::invalid_argument("workers + managers exceed available physical cores ("+std::to_string(cores.size())+"); reduce --threads or use --no-pin");
      manager_cpus.assign(cores.begin()+opt.threads,cores.begin()+opt.threads+managers);
    }
    std::unique_ptr<PairStore> owned;
    switch (opt.store) {
      case StoreKind::OrderFree: owned=std::make_unique<OrderFreePairStore>(opt.threads,params); break;
      case StoreKind::Central: owned=std::make_unique<CentralPairStore>(opt.threads,params,manager_cpus); break;
      case StoreKind::Sharded: owned=std::make_unique<ShardedPairStore>(opt.threads,managers,params,manager_cpus); break;
      case StoreKind::GlobalLock: owned=std::make_unique<GlobalLockPairStore>(opt.threads,params); break;
      default: throw std::invalid_argument("parallel engine requires a parallel store");
    }
    auto& store=*owned;
    const auto placement_start = std::chrono::steady_clock::now();
    ParallelEngine engine(opt, c, plan);
    const double placement_setup_s = std::chrono::duration<double>(
        std::chrono::steady_clock::now() - placement_start).count();
    LpContext ctx{&engine, &store, 0, nullptr};
    World world(c, plan, opt.seed, ctx);
    auto r = make_run_result(opt, c);
    r.setup_s = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    engine.run(world.lps, store, plan.sim_time_ns());
    r.setup_s += engine.setup_s();
    r.wall_s = engine.wall_s(); r.events = engine.events(); r.windows = engine.windows();
    r.lookahead_ns = plan.lookahead_ns(); r.pinned = engine.pinned();
    r.phase = engine.phase_times(); r.extra = engine.extra();
    r.extra["placement_setup_s"] = placement_setup_s;
    const auto counters = world.counters();
    r.metrics = metrics(counters, store, r);
    r.extra.update(store.instrumentation());
    if (!managers) { r.extra["manager_threads"]=0; r.extra["manager_cpus"]=nlohmann::json::array(); }
    r.extra["events_per_s"] = r.wall_s > 0 ? static_cast<double>(r.events) / r.wall_s : 0;
    r.extra["pending_photon_arrivals"] = engine.pending_arrivals();
    const auto& counts = r.metrics["counts"];
    r.extra["released_pair_states"] = counts["pairs_created"].get<std::uint64_t>() +
        counts["swaps_succeeded"].get<std::uint64_t>() - store.live_pairs();
    r.extra["lp_events"] = nlohmann::json::array();
    for (const auto& lp : counters) {
      std::uint64_t n = 0;
      for (auto count : lp.events_by_type) n += count;
      r.extra["lp_events"].push_back(n);
    }
    return r;
  }
  std::unique_ptr<Trace> trace;
  if (!opt.trace_dir.empty()) trace = std::make_unique<Trace>(opt.trace_dir, c, plan, opt.seed);
  SerialPairStore store(params, trace.get());
  SerialEngine engine(opt.serial_legacy_heap,opt.pilot);
  LpContext ctx{&engine, &store, 0, trace.get()};
  World world(c, plan, opt.seed, ctx);
  auto r = make_run_result(opt, c);
  r.setup_s = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
  engine.run(world.lps, ctx, plan.sim_time_ns());
  r.wall_s = engine.wall_s(); r.events = engine.events(); r.lookahead_ns = plan.lookahead_ns();
#ifndef NOSIG_NO_INSTR
  r.phase.observe = store.observe_s(); r.phase.event = r.wall_s - r.phase.observe;
  r.extra["instrumented"]=true;
#else
  r.extra["instrumented"]=false;
#endif
  const auto counters = world.counters();
  r.metrics = metrics(counters, store, r);
  r.extra["events_per_s"] = static_cast<double>(r.events) / r.wall_s;
  r.extra["pending_photon_arrivals"] = engine.pending_arrivals();
  r.extra["released_pair_states"] = store.released_states();
  r.extra["lp_events"] = nlohmann::json::array();
  for (const auto& lp : counters) {
    std::uint64_t n = 0;
    for (auto count : lp.events_by_type) n += count;
    r.extra["lp_events"].push_back(n);
  }
  if (opt.pilot) {
    r.extra["station_pair_counts"]=engine.pairing_counts();
    auto station_measurements = nlohmann::json::array();
    for (auto lp = static_cast<std::size_t>(plan.num_satellites()); lp < counters.size(); ++lp)
      station_measurements.push_back(counters[lp].measured);
    r.extra["station_measurements"] = std::move(station_measurements);
    r.extra["lp_memory_counts"]=nlohmann::json::array();
    for (std::size_t lp=0;lp<world.lps.size();++lp)
      r.extra["lp_memory_counts"].push_back(c.mode==Mode::Memory && lp>=static_cast<std::size_t>(plan.num_satellites()) ? c.station.memories : 0);
  }
  if (trace) trace->close();
  return r;
}
} // namespace nosig
