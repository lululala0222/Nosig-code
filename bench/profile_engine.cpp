// Diagnostic CLI compatible with scripts/bench.sh; sampled spans require
// -DCMAKE_CXX_FLAGS=-DNOSIG_PERF_PROFILE. Use a separate build tree.
#include <cstdio>
#include "core/perf_profile.hpp"
#include "core/result.hpp"
#include "engine/run.hpp"
#include "engine/serial_engine.hpp"
#include "model/world.hpp"
#include "store/serial_store.hpp"
using namespace nosig;
#ifdef NOSIG_PERF_PROFILE
namespace {
struct ProfileStore final : PairStore {
  SerialPairStore store;
  explicit ProfileStore(StoreParams p):store(p){}
  PairState* create_pair(int w,lp_id_t o,std::uint64_t uid,double f,sim_time_t t) override {
    NOSIG_PERF_SCOPE(Create); return store.create_pair(w,o,uid,f,t);
  }
  LocalResult apply(int w,QubitRef q,lp_id_t o,sim_time_t t,const LocalOp& op) override {
    NOSIG_PERF_SCOPE(Apply); return store.apply(w,q,o,t,op);
  }
  int bsm(int w,QubitRef a,QubitRef b,lp_id_t o,sim_time_t t,double u,std::uint64_t uid) override {
    NOSIG_PERF_SCOPE(Bsm); return store.bsm(w,a,b,o,t,u,uid);
  }
  ObsTotals totals() const override { return store.totals(); }
  std::uint64_t live_pairs() const override { return store.live_pairs(); }
};
RunResult profile_serial(const Options& opt,const Config& c) {
  const auto plan=ContactPlan::make(c,opt.seed);
  ProfileStore store({c.station.t2_s,true}); SerialEngine engine;
  LpContext ctx{&engine,&store,0,nullptr}; World world(c,plan,opt.seed,ctx);
  engine.run(world.lps,ctx,plan.sim_time_ns());
  auto r=make_run_result(opt,c);
  r.events=engine.events(); r.wall_s=engine.wall_s(); r.lookahead_ns=plan.lookahead_ns();
  r.phase.observe=store.store.observe_s(); r.phase.event=r.wall_s-r.phase.observe;
  r.metrics=aggregate_metrics(world.counters(),store.totals(),r.events,r.lookahead_ns,plan.sim_time_ns(),store.live_pairs());
  r.extra["profile"]={perf_counters.json()};
  r.extra["instrumented"]=true;
  return r;
}
} // namespace
#endif
int main(int argc,char** argv) {
#ifdef NOSIG_PERF_PROFILE
  try {
    const auto opt=parse_cli(argc,argv); auto c=load_config(opt.config_path);
    if (!opt.trace_dir.empty() || opt.pilot || opt.serial_legacy_heap)
      throw std::invalid_argument("profile_engine does not support trace, pilot, or legacy-heap runs");
    if(opt.sim_time_s)c.sim_time_s=*opt.sim_time_s;
    const auto r=opt.engine==EngineKind::Serial ? profile_serial(opt,c) : run_simulation(opt,c);
    append_jsonl(opt.out,to_json(r)); return 0;
  } catch(const std::exception& e) { std::fprintf(stderr,"%s\n",e.what()); return 1; }
#else
  (void)argc; (void)argv;
  std::fputs("configure with -DCMAKE_CXX_FLAGS=-DNOSIG_PERF_PROFILE\n",stderr); return 2;
#endif
}
