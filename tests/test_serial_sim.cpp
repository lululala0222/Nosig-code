#include <doctest/doctest.h>
#include <cmath>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <unistd.h>
#include "engine/run.hpp"
#include "engine/heap.hpp"
#include "model/world.hpp"
#include "store/serial_store.hpp"
using namespace nosig;
namespace {
Config small_config(Mode mode = Mode::Direct) {
  return config_from_json({{"name","fixed"},{"mode",to_string(mode)},{"sim_time_s",.2},
    {"constellation",{{"planes",1},{"sats_per_plane",2},{"phasing",0},{"static_ecef",{{"lat_deg",0},{"lon_deg",0}}}}},
    {"ground",{{"min_gs_km",100},{"stations", {{{"lat_deg",0},{"lon_deg",0},{"region",0}},
      {{"lat_deg",0},{"lon_deg",-2.3},{"region",0}}, {{"lat_deg",2.3},{"lon_deg",0},{"region",0}},
      {{"lat_deg",0},{"lon_deg",2.3},{"region",0}}}}}},
    {"source",{{"rate_hz",1e7}}},{"contact",{{"step_s",.005}}},
    {"station",{{"e_det",0},{"p_swap",1},{"cutoff_ms",5},{"memories",32}}}});
}
Options options(std::uint64_t seed = 1) { Options o; o.seed = seed; return o; }
std::string gz(const std::filesystem::path& p) {
  // Test paths are generated from a numeric pid, with no shell metacharacters.
  FILE* f = popen(("gzip -dc " + p.string()).c_str(),"r");
  if (!f) throw std::runtime_error("gzip test reader failed");
  std::string s; char b[4096];
  while (auto n = std::fread(b,1,sizeof b,f)) s.append(b,n);
  if (pclose(f)) throw std::runtime_error("gzip test reader exit failure");
  return s;
}
struct ProbeSink final : EventSink {
  EventHeap heap;
  sim_time_t now = 0, lookahead = 0;
  std::uint64_t cross = 0;
  void push(const Event& e) override {
    REQUIRE(e.time >= now);
    if (e.src != e.dst) { REQUIRE(e.time-now >= lookahead); ++cross; }
    heap.push(e);
  }
};
}
TEST_CASE("serial simulation: QBER is analytic, including two independent detector flips") {
  auto c = small_config(); c.sim_time_s = 1.; c.source.rate_hz = 1e9;
  c.source.f0 = .91; c.station.t2_s = 0;
  for (double e : {0.,.07}) {
    c.station.e_det = e;
    const auto r = run_simulation(options(77),c);
    const auto& m = r.metrics;
    const double n = m["counts"]["sifted_bits"].get<double>();
    const double q = 2*(1-c.source.f0)/3;
    // Independent detector errors disagree with probability d=2e(1-e).
    // P(error) = q(1-d)+(1-q)d = q + 2e(1-e)(1-2q).
    const double expected = q+2*e*(1-e)*(1-2*q);
    const double actual = m["outcomes"]["qber"];
    INFO("e_det=" << e << " n=" << n << " QBER=" << actual << " expected=" << expected);
    REQUIRE(n > 100000);
    CHECK(std::abs(actual-expected) < 3*std::sqrt(expected*(1-expected)/n));
  }
}
TEST_CASE("serial simulation: metrics repeat byte for byte; physics cannot affect counts") {
  for (auto mode : {Mode::Direct,Mode::Memory}) {
    auto c = small_config(mode);
    auto a = run_simulation(options(),c), b = run_simulation(options(),c), d = run_simulation(options(2),c);
    CHECK(a.metrics.dump() == b.metrics.dump());
    CHECK(a.metrics.dump() != d.metrics.dump());
    c.source.f0 = .25;
    const auto changed = run_simulation(options(),c);
    CHECK(a.events == changed.events);
    CHECK(a.metrics["counts"] == changed.metrics["counts"]);
    const auto& counts = a.metrics["counts"];
    CHECK(2*counts["pairs_created"].get<std::uint64_t>() == counts["arrivals"].get<std::uint64_t>() + a.extra["pending_photon_arrivals"].get<std::uint64_t>());
    const auto allocated = counts["pairs_created"].get<std::uint64_t>() + counts["swaps_succeeded"].get<std::uint64_t>();
    CHECK(allocated == a.extra["released_pair_states"].get<std::uint64_t>() + a.metrics["derived"]["live_pairs_end"].get<std::uint64_t>());
    // Each successful BSM consumes two one-hop states, but creates one final observable.
    CHECK(a.extra["released_pair_states"].get<std::uint64_t>() >= counts["finalized_pairs"].get<std::uint64_t>());
  }
}
TEST_CASE("serial simulation: fixed draw deltas per handler are independent of F0; O2 holds") {
  for (auto mode : {Mode::Direct,Mode::Memory}) {
    auto config = small_config(mode);
    std::vector<std::uint64_t> deltas;
    for (int run = 0; run < 2; ++run) {
      config.source.f0 = run == 0 ? .98 : .25;
      auto p = ContactPlan::build(config,1);
      SerialPairStore store({config.station.t2_s,true});
      ProbeSink sink; sink.lookahead = p.lookahead_ns();
      LpContext ctx{&sink,&store,0,nullptr};
      World world(config,p,1,ctx);
      std::size_t i = 0;
      while (!sink.heap.empty() && sink.heap.top().time < p.sim_time_ns()) {
        const auto e = sink.heap.pop(); sink.now = e.time;
        auto& lp = *world.lps[e.dst];
        const auto before = lp.rng.draws();
        const auto counts = lp.counters;
        lp.handle(e,ctx);
        const auto d = lp.rng.draws()-before;
        if (run == 0) deltas.push_back(d);
        else { REQUIRE(i < deltas.size()); REQUIRE(d == deltas[i]); }
        if (e.type == EventType::PhotonArrival) {
          if (mode == Mode::Direct) REQUIRE(d == 3);
          else {
            const auto swaps = lp.counters.swaps_attempted-counts.swaps_attempted;
            const auto ok = lp.counters.swaps_succeeded-counts.swaps_succeeded;
            REQUIRE(d == swaps+ok);
          }
        } else if (e.type == EventType::Emit) REQUIRE(d == 1);
        else if (e.type == EventType::Cutoff) REQUIRE(d == 0);
        else if (e.type == EventType::SwapResult) {
          REQUIRE(d == 3*(lp.counters.delivered_halves-counts.delivered_halves));
        } else if (e.type == EventType::ContactStep) {
          const auto visible = p.visible(e.dst,static_cast<int>(e.a));
          std::uint64_t expected = 0;
          if (mode == Mode::Direct) expected = (visible.empty()?0:visible.size()-1) + std::min<std::size_t>(config.source.pairs_per_sat,visible.size()/2);
          else {
            std::size_t hubs = 0, leaves = 0;
            for (const auto& v : visible) (p.stations()[v.station].index_in_region%2 == 0 ? hubs : leaves)++;
            expected = (hubs?hubs-1:0)+(leaves?leaves-1:0)+std::min<std::size_t>(config.source.pairs_per_sat,hubs ? leaves : 0);
          }
          REQUIRE(d == expected);
        }
        ++i;
      }
      if (run == 1) CHECK(i == deltas.size());
      CHECK(sink.cross > 0);
    }
  }
  // Exercise the shipped geometry in addition to the static, deterministic test geometry.
  for (const char* name : {"S_direct", "S_memory"}) {
    auto c = load_config(std::string(NOSIG_SOURCE_DIR)+"/configs/"+name+".json");
    c.sim_time_s = .1;
    auto p = ContactPlan::build(c,1);
    ProbeSink sink; sink.lookahead = p.lookahead_ns(); SerialPairStore store({1,true});
    LpContext ctx{&sink,&store,0,nullptr}; World world(c,p,1,ctx);
    while (!sink.heap.empty() && sink.heap.top().time < p.sim_time_ns()) {
      auto e = sink.heap.pop(); sink.now = e.time; world.lps[e.dst]->handle(e,ctx);
    }
    CHECK(sink.cross > 0);
  }
}
TEST_CASE("serial simulation: memory deliveries obey the fidelity bound, and traces reconcile") {
  const auto dir = std::filesystem::temp_directory_path() / ("nosig-p3-trace-"+std::to_string(getpid()));
  auto c = small_config(Mode::Memory); c.sim_time_s = .5; c.trace.max_ops_time_s = .007;
  auto opt = options(); opt.trace_dir = dir.string(); opt.obs = ObsMode::Naive;
  const auto r = run_simulation(opt,c);
  const auto& counts = r.metrics["counts"];
  REQUIRE(counts["delivered_pairs"].get<int>() > 0);
  const double bound = c.source.f0*c.source.f0+(1-c.source.f0)*(1-c.source.f0)/3;
  CHECK(r.metrics["outcomes"]["fidelity_deferred_mean"].get<double>() <= bound+1e-12);
  std::istringstream obs(gz(dir/"obs.csv.gz")); std::string line; std::getline(obs,line);
  std::uint64_t n = 0;
  while (std::getline(obs,line)) {
    const auto last = line.rfind(','); const double f = std::stod(line.substr(last+1));
    CHECK(f >= .25-1e-12); CHECK(f <= bound+1e-12); ++n;
  }
  CHECK(n == counts["delivered_pairs"].get<std::uint64_t>());
  std::istringstream bins(gz(dir/"lp_bins.csv.gz")); std::getline(bins,line);
  std::uint64_t events = 0;
  while (std::getline(bins,line)) events += std::stoull(line.substr(line.rfind(',')+1));
  CHECK(events == r.events);
  std::ifstream meta_file(dir/"trace.json"); nlohmann::json meta; meta_file >> meta;
  CHECK(meta["lookahead_ns"] == r.lookahead_ns);
  CHECK(meta["ops_end_ns"] == 7'000'000);
  CHECK(meta["seed"] == 1);
  std::istringstream windows(gz(dir/"window_bins.csv.gz")); std::getline(windows,line);
  std::uint64_t prefix_events = 0;
  while (std::getline(windows,line)) {
    const auto first = line.find(','), last = line.rfind(',');
    const auto window = std::stoll(line.substr(first+1,last-first-1));
    CHECK(window >= 0); CHECK(window*r.lookahead_ns < 7'000'000);
    prefix_events += std::stoull(line.substr(last+1));
  }
  auto prefix = c; prefix.sim_time_s = .007;
  CHECK(prefix_events == run_simulation(options(),prefix).events);
  std::istringstream ops(gz(dir/"ops.csv.gz")); std::getline(ops,line);
  std::uint64_t ops_n = 0;
  while (std::getline(ops,line)) { CHECK(std::stoll(line.substr(0,line.find(','))) < 7'000'000); ++ops_n; }
  CHECK(ops_n > 0);
  std::istringstream naive(gz(dir/"naive.csv.gz")); std::getline(naive,line); std::uint64_t naive_n = 0;
  while (std::getline(naive,line)) ++naive_n;
  CHECK(naive_n == counts["naive_reads"].get<std::uint64_t>());
  std::ifstream lps(dir/"lps.csv"); std::uint64_t lps_n = 0; std::getline(lps,line);
  while (std::getline(lps,line)) ++lps_n;
  CHECK(lps_n == c.num_satellites()+c.num_stations());
  std::filesystem::remove_all(dir);
}
TEST_CASE("config P3: explicit stations, fixed orbits, static ECEF, and trace cap round trip and affect cache keys") {
  auto c = small_config();
  auto p = ContactPlan::build(c,1);
  CHECK(p.num_stations() == 4); CHECK(p.stations()[3].index_in_region == 3);
  Constellation static_orbit(c,1);
  CHECK(static_orbit.ecef(0,0).x == static_orbit.ecef(0,123).x);
  CHECK(config_hash(config_from_json(to_json(c))) == config_hash(c));
  const auto key = ContactPlan::cache_key(c,1);
  c.ground.stations->at(1).lon_deg -= .1;
  CHECK(ContactPlan::cache_key(c,1) != key);
  auto copy = c; copy.constellation.static_ecef->lon_deg = .5;
  CHECK(ContactPlan::cache_key(c,1) != ContactPlan::cache_key(copy,1));
  c.constellation.static_ecef.reset(); c.constellation.explicit_orbit = ExplicitOrbitConfig{20,30,100};
  copy = c; copy.constellation.explicit_orbit->phase_deg = 31;
  CHECK(ContactPlan::cache_key(c,1) != ContactPlan::cache_key(copy,1));
  CHECK(config_hash(config_from_json(to_json(c))) == config_hash(c));
  Constellation orbit1(c,1), orbit2(c,2);
  CHECK(orbit1.start_epoch_s() == 100);
  CHECK(orbit1.ecef(0,100).x == orbit2.ecef(0,100).x);
  auto j = to_json(c); j["ground"]["stations"][0]["typo"] = 1;
  CHECK_THROWS_AS(config_from_json(j),ConfigError);
  j = to_json(c); j["constellation"]["explicit"]["typo"] = 1;
  CHECK_THROWS_AS(config_from_json(j),ConfigError);
  j = to_json(small_config()); j["constellation"]["static_ecef"]["typo"] = 1;
  CHECK_THROWS_AS(config_from_json(j),ConfigError);
  copy = c; copy.constellation.planes = 2;
  CHECK_THROWS_AS(validate(copy),ConfigError);
  copy = c; copy.constellation.static_ecef = StaticEcefConfig{};
  CHECK_THROWS_AS(validate(copy),ConfigError);
  copy = c; copy.ground.stations->at(0).region = -1;
  CHECK_THROWS_AS(validate(copy),ConfigError);
  copy = c; copy.ground.stations->at(1) = copy.ground.stations->at(0);
  CHECK_THROWS_AS(ContactPlan::build(copy,1),ConfigError);
}
TEST_CASE("config P3: Micius calibrated pass and rate") {
  const auto c = load_config(std::string(NOSIG_SOURCE_DIR)+"/configs/micius.json");
  const auto p = ContactPlan::build(c,1);
  int simultaneous = 0;
  double min_loss = 1e9, max_loss = 0;
  for (int step = 0; step < p.num_steps(); ++step) {
    auto v = p.visible(0,step);
    if (v.size() != 2) continue;
    ++simultaneous;
    const double loss = -10*std::log10(v[0].eta*v[1].eta);
    min_loss = std::min(min_loss,loss); max_loss = std::max(max_loss,loss);
  }
  CHECK(simultaneous >= 265); CHECK(simultaneous <= 285);
  CHECK(min_loss >= 63); CHECK(min_loss <= 65); CHECK(max_loss >= 80); CHECK(max_loss <= 84);
  const auto r = run_simulation(options(),c);
  const double hz = r.metrics["derived"]["coincidence_rate_hz"];
  INFO("Micius overlap=" << simultaneous << "s loss=" << min_loss << ".." << max_loss << "dB coincidence=" << hz << "Hz");
  CHECK(hz >= .1); CHECK(hz <= 10);
}
TEST_CASE("config P3: micro_race produces about 100000 deliveries with cutoff races") {
  const auto c = load_config(std::string(NOSIG_SOURCE_DIR)+"/configs/micro_race.json");
  auto opt = options(); opt.obs = ObsMode::Naive;
  const auto r = run_simulation(opt,c);
  const auto deferred = run_simulation(options(),c);
  auto protocol_counts = r.metrics["counts"];
  REQUIRE(protocol_counts["naive_reads"].get<std::uint64_t>() > 0);
  CHECK(r.extra["delivery_time_reads"] == protocol_counts["naive_reads"]);
  CHECK(deferred.extra["delivery_time_reads"] == 0);
  protocol_counts.erase("naive_reads");
  CHECK(deferred.metrics["counts"] == protocol_counts);
  CHECK(deferred.metrics["outcomes"]["fidelity_naive_mean"].is_null());
  CHECK(deferred.metrics["outcomes"]["fidelity_naive_n"].is_null());
  CHECK(deferred.metrics["outcomes"]["fidelity_deferred_mean"] ==
        r.metrics["outcomes"]["fidelity_deferred_mean"]);
  const auto n = r.metrics["counts"]["delivered_pairs"].get<std::uint64_t>();
  CHECK(n >= 100000); CHECK(n <= 200000);
  CHECK(r.metrics["counts"]["discards_cutoff"].get<std::uint64_t>() > n/10);
  CHECK(r.metrics["outcomes"]["fidelity_naive_mean"].get<double>() > r.metrics["outcomes"]["fidelity_deferred_mean"].get<double>());
}

TEST_CASE("serial: optimized queue exactly preserves legacy heap metrics and tracing") {
  for (auto mode : {Mode::Direct, Mode::Memory}) for (unsigned seed : {1u,2u,5u}) {
    auto c = small_config(mode);
    auto opt = options(seed);
    const auto current = run_simulation(opt,c);
    opt.serial_legacy_heap = true;
    const auto legacy = run_simulation(opt,c);
    CHECK(current.events == legacy.events);
    CHECK(current.metrics.dump() == legacy.metrics.dump());
    CHECK(current.extra["lp_events"] == legacy.extra["lp_events"]);
    const auto dir = std::filesystem::temp_directory_path()/ ("nosig-p6-trace-"+std::to_string(getpid()));
    opt.serial_legacy_heap = false; opt.trace_dir = dir.string();
    CHECK(run_simulation(opt,c).metrics.dump() == current.metrics.dump());
    std::filesystem::remove_all(dir);
  }
}
