#include <doctest/doctest.h>
#include <vector>
#include "model/station_lp.hpp"
#include "model/satellite_lp.hpp"
#include "store/serial_store.hpp"
using namespace nosig;
namespace {
Config config(double success = 1) {
  return config_from_json({{"name","station-test"},{"mode","memory"},{"sim_time_s",.1},
    {"constellation",{{"planes",1},{"sats_per_plane",1},{"phasing",0},{"static_ecef",{{"lat_deg",0},{"lon_deg",0}}}}},
    {"ground",{{"min_gs_km",100},{"stations", {{{"lat_deg",0},{"lon_deg",0},{"region",0}},
    {{"lat_deg",0},{"lon_deg",-2.3},{"region",0}},{{"lat_deg",2.3},{"lon_deg",0},{"region",0}},
    {{"lat_deg",0},{"lon_deg",2.3},{"region",0}}}}}},
    {"station",{{"memories",2},{"p_swap",success},{"cutoff_ms",3}}}});
}
struct Sink final : EventSink {
  std::vector<Event> sent;
  void push(const Event& e) override { sent.push_back(e); }
};
Event photon(PairState* p, std::uint64_t uid, lp_id_t partner, sim_time_t time) {
  Event e{}; e.type = EventType::PhotonArrival; e.pair = p; e.b = uid; e.a = partner; e.time = time;
  return e;
}
}
TEST_CASE("station: no-memory discard, generation-safe cutoffs, and uid-safe late swap messages") {
  auto c = config(); c.station.memories = 1;
  const auto p = ContactPlan::build(c,1);
  StationLP leaf(2,1,1,c,p);
  Sink sink; SerialPairStore store({1,true}); LpContext ctx{&sink,&store,0,nullptr};
  auto* a = store.create_pair(0,0,1,.98,0);
  leaf.handle(photon(a,1,1,2'000'000),ctx);
  REQUIRE(sink.sent.size() == 1); const auto cutoff = sink.sent[0];
  auto* b = store.create_pair(0,0,2,.98,0);
  const auto before = leaf.rng.draws();
  leaf.handle(photon(b,2,1,2'000'001),ctx);
  CHECK(leaf.counters.discards_no_memory == 1); CHECK(leaf.rng.draws() == before);
  leaf.handle(cutoff,ctx); CHECK(leaf.counters.discards_cutoff == 1);
  auto* d = store.create_pair(0,0,3,.98,0);
  leaf.handle(photon(d,3,1,cutoff.time),ctx);
  // An old timer cannot discard a new occupant of the same slot.
  leaf.handle(cutoff,ctx); CHECK(leaf.counters.discards_cutoff == 1);
  Event late{}; late.type = EventType::SwapResult; late.b = 1; late.flags = kSwapSuccess; late.time = cutoff.time;
  leaf.handle(late,ctx); CHECK(leaf.counters.delivered_halves == 0); CHECK(leaf.rng.draws() == before);
  late.b = 3; late.flags = 0; leaf.handle(late,ctx);
  CHECK(leaf.counters.discards_swap_failed == 1); CHECK(leaf.rng.draws() == before);
  leaf.handle(sink.sent.back(),ctx); CHECK(leaf.counters.discards_cutoff == 1);
}
TEST_CASE("station: hub swaps only distinct partners; messages correct exactly the newer end") {
  for (double success : {0.,1.}) {
    const auto c = config(success);
    const auto p = ContactPlan::build(c,1);
    StationLP hub(1,7,0,c,p), leaf_a(2,7,1,c,p), leaf_b(4,7,3,c,p);
    Sink sink; SerialPairStore store({1,true}); LpContext ctx{&sink,&store,0,nullptr};
    auto* a = store.create_pair(0,0,1,.98,0);
    auto* b = store.create_pair(0,0,2,.98,0);
    auto ea = photon(a,1,2,2'000'000), eb = photon(b,2,4,2'000'100);
    hub.handle(ea,ctx); const auto before = hub.rng.draws(); hub.handle(eb,ctx);
    CHECK(hub.counters.swaps_attempted == 1); CHECK(hub.counters.swaps_succeeded == static_cast<std::uint64_t>(success));
    CHECK(hub.rng.draws()-before == 1+static_cast<std::uint64_t>(success));
    std::vector<Event> results;
    for (auto e : sink.sent) if (e.type == EventType::SwapResult) results.push_back(e);
    REQUIRE(results.size() == 2);
    CHECK(results[0].dst == 2); CHECK(results[0].b == 1); CHECK((results[0].flags & kSwapCorrects) == 0);
    CHECK(results[1].dst == 4); CHECK(results[1].b == 2); CHECK((results[1].flags & kSwapCorrects) != 0);
    CHECK(results[0].time-eb.time >= p.lookahead_ns());
    // The outer photons may arrive after the BSM and must resolve forwarding on acquisition.
    ea.qubit = 1; ea.a = 1; eb.qubit = 1; eb.a = 1;
    leaf_a.handle(ea,ctx); leaf_b.handle(eb,ctx);
    leaf_a.handle(results[0],ctx); leaf_b.handle(results[1],ctx);
    CHECK(leaf_a.counters.delivered_halves == static_cast<std::uint64_t>(success));
    CHECK(leaf_b.counters.delivered_halves == static_cast<std::uint64_t>(success));
    CHECK(store.live_pairs() == 0);
  }
  const auto c = config(); const auto p = ContactPlan::build(c,1);
  StationLP hub(1,1,0,c,p); Sink sink; SerialPairStore store({1,true}); LpContext ctx{&sink,&store,0,nullptr};
  auto* a = store.create_pair(0,0,1,.98,0); auto* b = store.create_pair(0,0,2,.98,0);
  hub.handle(photon(a,1,2,2'000'000),ctx); hub.handle(photon(b,2,2,2'000'001),ctx);
  CHECK(hub.counters.swaps_attempted == 0); CHECK(hub.rng.draws() == 0);
}
TEST_CASE("satellite: stale emission consumes no draws and touches no pairs") {
  const auto c = config(); const auto p = ContactPlan::build(c,1);
  Sink sink; SerialPairStore store({1,true}); LpContext ctx{&sink,&store,0,nullptr};
  SatelliteLP sat(0,1,c,p,ctx);
  sat.handle(sink.sent.front(),ctx); const auto draws = sat.rng.draws();
  Event stale{}; stale.type = EventType::Emit; stale.b = 0;
  sat.handle(stale,ctx);
  CHECK(sat.rng.draws() == draws); CHECK(store.live_pairs() == 0);
}
TEST_CASE("satellite memory chains share the first shuffled hub with distinct leaves") {
  auto c = config(); c.source.pairs_per_sat = 2;
  const auto p = ContactPlan::build(c,1);
  Sink sink; SerialPairStore store({1,true}); LpContext ctx{&sink,&store,0,nullptr};
  SatelliteLP sat(0,1,c,p,ctx);
  sat.handle(sink.sent.front(),ctx);
  // Two hubs and two leaves: exactly one shuffle draw per list, then one gap per chain.
  CHECK(sat.rng.draws() == 4);
  Event emit{}; emit.type = EventType::Emit; emit.b = 1;
  const auto start = sink.sent.size();
  sat.handle(emit,ctx); emit.a = 1; sat.handle(emit,ctx);
  std::vector<Event> arrivals;
  for (auto i = start; i < sink.sent.size(); ++i)
    if (sink.sent[i].type == EventType::PhotonArrival) arrivals.push_back(sink.sent[i]);
  REQUIRE(arrivals.size() == 4);
  CHECK(arrivals[0].dst == arrivals[2].dst);
  CHECK(arrivals[1].dst != arrivals[3].dst);
}
#if defined(__unix__)
#include <csignal>
#include <sys/wait.h>
#include <unistd.h>
TEST_CASE("unexpected station and satellite event types abort in Release too") {
  for (int target = 0; target < 3; ++target) {
    const auto pid = fork(); REQUIRE(pid >= 0);
    if (pid == 0) {
      std::signal(SIGABRT,SIG_DFL);
      const auto c = config(); const auto p = ContactPlan::build(c,1);
      Sink sink; SerialPairStore store({1,true}); LpContext ctx{&sink,&store,0,nullptr};
      Event e{};
      if (target == 0) { StationLP lp(1,1,0,c,p); e.type = EventType::Emit; lp.handle(e,ctx); }
      if (target == 1) { SatelliteLP lp(0,1,c,p,ctx); e.type = EventType::Cutoff; lp.handle(e,ctx); }
      if (target == 2) { StationLP lp(1,1,0,c,p); e.type = EventType::kCount; lp.handle(e,ctx); }
      _exit(0);
    }
    int status = 0; REQUIRE(waitpid(pid,&status,0) == pid);
    REQUIRE(WIFSIGNALED(status)); CHECK(WTERMSIG(status) == SIGABRT);
  }
}
#endif
