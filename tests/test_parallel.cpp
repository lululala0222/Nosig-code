#include <doctest/doctest.h>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <numeric>
#include <unistd.h>
#include "engine/affinity.hpp"
#include "engine/parallel_engine.hpp"
#include "engine/run.hpp"

using namespace nosig;
namespace {
Config small() {
  auto c = load_config(std::string(NOSIG_SOURCE_DIR) + "/configs/micro_race.json");
  c.sim_time_s = .03;
  return c;
}
Options parallel(int t, SchedKind sched = SchedKind::Dynamic) {
  Options opt;
  opt.engine = EngineKind::Parallel; opt.store = StoreKind::OrderFree;
  opt.sched = sched; opt.threads = t; opt.pin = false;
  return opt;
}
class Probe final : public Lp {
 public:
  Probe(lp_id_t id, sim_time_t l) : Lp(id, 1, l), delay_(l) {}
  void handle(const Event& e, LpContext& ctx) override {
    begin(e);
    seen.push_back(e);
    if (e.a == 0) {
      Event next{}; next.a = 1;
      send(ctx, id, e.time, next);
      send(ctx, 1 - id, e.time + delay_, next);
    }
  }
  std::vector<Event> seen;
 private:
  sim_time_t delay_;
};
}
TEST_CASE("parallel: self sends, exact window boundary, exclusive end, empty queues") {
  auto c = small();
  const auto plan = ContactPlan::build(c, 1);
  const auto l = plan.lookahead_ns();
  // A probe uses the real L; schedule a cross event at L from an initial event at L-10.
  // Its timestamp is safely >= W_end by setting a run end of L.
  for (int t : {1, 2, 8}) {
    auto opt = parallel(t);
    ParallelEngine engine(opt, c, plan);
    OrderFreePairStore store(t, {});
    std::vector<std::unique_ptr<Lp>> lps;
    for (int id = 0; id < c.num_satellites() + c.num_stations(); ++id)
      lps.push_back(std::make_unique<Probe>(id, 10));
    Event initial{}; initial.time = l - 10; initial.a = 0;
    engine.push(initial);
    engine.run(lps, store, l);
    CHECK(engine.events() == 2);
    CHECK(engine.windows() == 1);
    const auto& seen = static_cast<Probe&>(*lps[0]).seen;
    REQUIRE(seen.size() == 2);
    CHECK(seen[0].time == seen[1].time);
    ParallelEngine empty(opt, c, plan);
    empty.run(lps, store, l);
    CHECK(empty.events() == 0); CHECK(empty.windows() == 0);
    const auto empty_extra = empty.extra();
    for (const auto* field : {"reassignments", "moved_lps", "moved_lps_mean", "stolen_lps",
                              "stolen_lps_mean", "non_owner_events", "non_owner_event_fraction"})
      CHECK(empty_extra[field].get<double>() == 0.);
    ParallelEngine boundary(opt, c, plan);
    std::vector<std::unique_ptr<Lp>> boundary_lps;
    for (int id = 0; id < c.num_satellites() + c.num_stations(); ++id)
      boundary_lps.push_back(std::make_unique<Probe>(id, l));
    initial.time = 0;
    boundary.push(initial);
    // Deliberately insert the tied source-1 events out of order.
    Event later{}; later.dst = 1; later.src = 1; later.time = l; later.a = 1;
    later.seq = 9; boundary.push(later);
    later.seq = 8; boundary.push(later);
    boundary.run(boundary_lps, store, 2 * l);
    CHECK(boundary.events() == 5); CHECK(boundary.windows() == 2);
    const auto& arrival = static_cast<Probe&>(*boundary_lps[1]).seen;
    REQUIRE(arrival.size() == 3);
    CHECK(arrival[0].src == 0); CHECK(arrival[1].seq == 8); CHECK(arrival[2].seq == 9);
  }
}
TEST_CASE("parallel: counts, windows, accounting and timing across schedulers and tuning knobs") {
  auto c = small();
  for (auto mode : {Mode::Direct, Mode::Memory}) {
    c.mode = mode;
    const auto serial = run_simulation(Options{}, c);
    const auto& counts = serial.metrics["counts"];
    Options serial_naive_options; serial_naive_options.obs = ObsMode::Naive;
    const auto serial_naive = run_simulation(serial_naive_options, c);
    std::uint64_t windows = 0;
    for (int t : {1, 2, 8}) for (auto sched : {SchedKind::Dynamic, SchedKind::DynamicClaim, SchedKind::StaticGeo}) {
      c.engine.chunk = t == 2 ? 4 : 0;
      c.engine.sticky_slack = t == 1 ? 0. : t == 2 ? .2 : .05;
      c.engine.resort_period = t == 8 ? 0 : -1;
      c.engine.spin_iters = t == 8 ? 0 : 64;
      const auto r = run_simulation(parallel(t, sched), c);
      CHECK(r.events == serial.events); CHECK(r.metrics["counts"] == counts);
      if (windows) CHECK(r.windows == windows);
      windows = r.windows;
      CHECK(r.metrics["outcomes"]["fidelity_naive_mean"].is_null());
      CHECK(r.metrics["outcomes"]["fidelity_naive_n"].is_null());
      CHECK(r.extra["delivery_time_reads"] == 0);
      CHECK_FALSE(r.pinned); CHECK(r.extra["cpus"].empty());
      CHECK(r.extra["worker_phase_s"]["event"].size() == static_cast<std::size_t>(t));
      if (r.extra["instrumented"].get<bool>()) CHECK(r.phase.event > 0);
      else CHECK(r.phase.event == 0);
      if (r.extra["instrumented"].get<bool>()) {
        const auto& stats=r.extra["round_stats"];
        CHECK(stats["events_mean"].get<double>()*r.windows==doctest::Approx(static_cast<double>(r.events)));
        CHECK(stats["lp_visits"]==r.windows*(c.num_satellites()+c.num_stations()));
        CHECK(stats["active_lps_mean"].get<double>()<=c.num_satellites()+c.num_stations());
        std::uint64_t calls=0;
        for (int w=0;w<t;++w) {
          const auto& sample=r.extra["wait_samples"][w];
          const auto n=sample["calls"].get<std::uint64_t>();calls+=n;
          CHECK(sample["samples"].get<std::uint64_t>()>=n/64);
          CHECK(sample["samples"].get<std::uint64_t>()<=(n+63)/64);
          CHECK(sample["unclamped_s"]==r.extra["wait_unclamped_s"][w]);
        }
        CHECK(calls==r.extra["lock_stats"]["acquisitions"]);
      }
      if (sched == SchedKind::Dynamic) {
        CHECK(r.extra["reassignments"] == r.extra["resorts"]);
        const auto reassignments = r.extra["reassignments"].get<std::uint64_t>();
        const auto moved = r.extra["moved_lps"].get<std::uint64_t>();
        const auto stolen = r.extra["stolen_lps"].get<std::uint64_t>();
        const auto non_owner = r.extra["non_owner_events"].get<std::uint64_t>();
        CHECK(r.extra["sticky_slack"] == c.engine.sticky_slack);
        CHECK(r.extra["moved_lps_mean"].get<double>() == doctest::Approx(reassignments ? double(moved)/reassignments : 0.));
        CHECK(r.extra["stolen_lps_mean"].get<double>() == doctest::Approx(double(stolen)/r.windows));
        CHECK(r.extra["non_owner_event_fraction"].get<double>() == doctest::Approx(double(non_owner)/r.events));
        CHECK(stolen <= r.windows*(c.num_satellites()+c.num_stations()));
        CHECK(non_owner <= r.events);
        if (t == 1) { CHECK(moved == 0); CHECK(stolen == 0); CHECK(non_owner == 0); }
      } else CHECK_FALSE(r.extra.contains("reassignments"));
      CHECK(r.phase.barrier >= 0); CHECK(r.wall_s > 0);
      CHECK(2 * counts["pairs_created"].get<std::uint64_t>() ==
            counts["arrivals"].get<std::uint64_t>() + r.extra["pending_photon_arrivals"].get<std::uint64_t>());
      auto opt = parallel(t, sched); opt.obs = ObsMode::Naive;
      const auto naive = run_simulation(opt, c);
      CHECK(naive.metrics["counts"] == serial_naive.metrics["counts"]);
    }
  }
}
TEST_CASE("parallel: draining an arrival earlier than a previously peeked future event") {
  const auto c=small();const auto plan=ContactPlan::build(c,1);const auto l=plan.lookahead_ns();
  for (int t : {1,2,8}) {
    ParallelEngine engine(parallel(t),c,plan);OrderFreePairStore store(t,{});
    std::vector<std::unique_ptr<Lp>> lps;
    for (int id=0;id<c.num_satellites()+c.num_stations();++id)
      lps.push_back(std::make_unique<Probe>(id,l));
    Event initial{};engine.push(initial);
    Event future{};future.dst=1;future.time=10*l;future.a=1;engine.push(future);
    engine.run(lps,store,2*l);
    CHECK(engine.events()==3);CHECK(engine.windows()==2);
    const auto& seen=static_cast<Probe&>(*lps[1]).seen;
    REQUIRE(seen.size()==1);CHECK(seen[0].time==l);
  }
}
TEST_CASE("parallel: scheduler placement, deterministic ties, resort frequency and oracle validation") {
  auto c = small(); const auto p = ContactPlan::build(c, 1);
  const auto n = c.num_satellites() + c.num_stations();
  Scheduler geo(SchedKind::StaticGeo, 2, p, c.engine);
  CHECK(geo.placement(0).size() == static_cast<std::size_t>(n / 2));
  CHECK(geo.placement(0)[0] == 0);
  // Station longitudes are 0, -2.2, 0, 2.3: satellite, then station 2, 1, 3, 4.
  CHECK(geo.placement(0)[1] == 2);
  std::vector<std::uint64_t> load(n, 0); load.back() = 10;
  c.engine.chunk = 0; c.engine.resort_period = 0;
  Scheduler dyn(SchedKind::DynamicClaim, 2, p, c.engine);
  CHECK(dyn.chunk() == 1);
  dyn.next_round(load, 1);
  CHECK(dyn.claim()[0] == static_cast<lp_id_t>(n - 1));
  CHECK(dyn.claim()[0] == 0); CHECK(dyn.resorts() == 1);
  c.engine.resort_period = -1;
  Scheduler periodic(SchedKind::DynamicClaim, 2, p, c.engine);
  CHECK(periodic.period() == 3);
  periodic.next_round(load, 1); CHECK(periodic.resorts() == 0);
  periodic.next_round(load, 3); CHECK(periodic.resorts() == 1);
  const auto file = std::filesystem::temp_directory_path() / ("nosig-oracle-" + std::to_string(getpid()));
  { std::ofstream f(file); f << "lp,events\n"; for (int id = 0; id < n; ++id) f << id << ',' << 10 - id << '\n'; }
  Scheduler oracle(SchedKind::StaticOracle, 2, p, c.engine, file.string());
  CHECK(oracle.placement(0)[0] == 0); CHECK(oracle.placement(1)[0] == 1);
  auto opt = parallel(2, SchedKind::StaticOracle); opt.oracle_load = file.string();
  const auto a = run_simulation(Options{}, c), b = run_simulation(opt, c);
  auto counts = a.metrics["counts"]; counts.erase("naive_reads");
  CHECK(b.metrics["counts"] == counts);
  { std::ofstream f(file); f << "lp,events\n0,1\n0,2\n"; }
  CHECK_THROWS(Scheduler(SchedKind::StaticOracle, 2, p, c.engine, file.string()));
  std::filesystem::remove(file);
}
TEST_CASE("parallel: physical core pinning restores caller affinity and rejects SMT oversubscription") {
  const auto before = physical_cpus(); REQUIRE_FALSE(before.empty());
  auto c = small(); c.sim_time_s = .003;
  auto opt = parallel(1); opt.pin = true;
  const auto r = run_simulation(opt, c);
  CHECK(r.pinned); REQUIRE(r.extra["cpus"].size() == 1);
  CHECK(r.extra["cpus"][0] == before[0]); CHECK(physical_cpus() == before);
  opt.threads = static_cast<int>(before.size()) + 1;
  CHECK_THROWS_WITH(run_simulation(opt, c), doctest::Contains("physical cores"));
}
TEST_CASE("parallel: CLI rejects traces") {
  const char* args[] = {"nosig", "--config", "test.json", "--engine", "parallel", "--trace", "trace"};
  CHECK_THROWS_AS(parse_cli(7, args), CliError);
}
TEST_CASE("P6 manager pinning reserves physical cores after worker CPUs and rejects excess budget") {
  const auto cores=physical_cpus();
  auto c=small(); c.sim_time_s=.003;
  for (auto kind : {StoreKind::Central,StoreKind::Sharded}) {
    const auto managers=kind==StoreKind::Central ? 1 : 4;
    auto opt=parallel(static_cast<int>(cores.size())); opt.store=kind;opt.pin=true;
    CHECK_THROWS_WITH(run_simulation(opt,c),doctest::Contains("workers + managers"));
    if (static_cast<int>(cores.size())<=managers) continue;
    opt.threads=static_cast<int>(cores.size())-managers;
    const auto r=run_simulation(opt,c);
    CHECK(r.extra["manager_threads"]==managers);
    REQUIRE(r.extra["manager_cpus"].size()==static_cast<std::size_t>(managers));
    for (int i=0;i<managers;++i) CHECK(r.extra["manager_cpus"][i]==cores[opt.threads+i]);
    CHECK(physical_cpus()==cores);
  }
}
TEST_CASE("P6 static-sa is deterministic and assigns every LP exactly once") {
  const auto c=small();const auto plan=ContactPlan::build(c,1);
  const auto path=std::filesystem::temp_directory_path()/("nosig-sa-"+std::to_string(getpid())+".csv");
  const auto n=plan.num_satellites()+plan.num_stations();
  { std::ofstream out(path);out<<"lp,events\n";for(int i=0;i<n;++i) out<<i<<','<<i+1<<'\n'; }
  { nlohmann::json j; j["seed"]=11;j["lp_memory_counts"]=std::vector<unsigned>(n,16);
    j["station_pair_counts"]={{n-2,n-1,1000}};std::ofstream out(path.string()+".sa.json");out<<j; }
  Scheduler a(SchedKind::StaticSa,2,plan,c.engine,path.string()),b(SchedKind::StaticSa,2,plan,c.engine,path.string());
  std::vector<int> assigned(n);
  for(int w=0;w<2;++w) {
    CHECK(std::vector<lp_id_t>(a.placement(w).begin(),a.placement(w).end())==std::vector<lp_id_t>(b.placement(w).begin(),b.placement(w).end()));
    for (auto lp:a.placement(w)) ++assigned[lp];
  }
  for (auto count:assigned) CHECK(count==1);
  std::filesystem::remove(path);std::filesystem::remove(path.string()+".sa.json");
}
