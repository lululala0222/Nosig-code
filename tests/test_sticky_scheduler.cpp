#include <doctest/doctest.h>

#include <algorithm>
#include <atomic>
#include <limits>
#include <numeric>
#include <thread>
#include "core/rng.hpp"
#include "engine/parallel_engine.hpp"

using namespace nosig;
namespace {
Config scenario() {
  auto c = load_config(std::string(NOSIG_SOURCE_DIR) + "/configs/micro_race.json");
  c.engine.resort_period = 0;
  return c;
}
std::vector<int> owners(const Scheduler& s, std::size_t n) {
  std::vector<int> result;
  for (lp_id_t lp = 0; lp < n; ++lp) result.push_back(s.owner(lp));
  return result;
}
}

TEST_CASE("sticky LPT: deterministic, complete, sorted, bounded, stable for unchanged loads") {
  auto c = scenario();
  // A larger plan exercises many nonuniform loads and empty owners.
  c.constellation.planes = 8; c.constellation.sats_per_plane = 8;
  c.constellation.static_ecef.reset();
  c.sim_time_s = .001;
  const auto p = ContactPlan::build(c, 1);
  const auto n = static_cast<std::size_t>(p.num_satellites() + p.num_stations());
  Rng rng(17, 0);
  for (int workers : {1, 2, 6, 80}) for (double slack : {0., .05, .2}) {
    c.engine.sticky_slack = slack;
    Scheduler a(SchedKind::Dynamic, workers, p, c.engine);
    Scheduler b(SchedKind::Dynamic, workers, p, c.engine);
    Scheduler geo(SchedKind::StaticGeo, workers, p, c.engine);
    for (int w = 0; w < workers; ++w)
      CHECK(std::equal(a.placement(w).begin(), a.placement(w).end(),
                       geo.placement(w).begin(), geo.placement(w).end()));
    for (unsigned round = 1; round <= 40; ++round) {
      std::vector<std::uint64_t> load(n);
      for (auto& x : load) x = rng.below(1000);
      load[0] = 0;
      if (round % 4 == 0) std::fill(load.begin(), load.end(), 0);
      if (round == 1) load[1] = std::numeric_limits<std::uint64_t>::max();
      auto copy = load;
      const auto before = owners(a, n);
      a.next_round(copy, round);
      CHECK(std::all_of(copy.begin(), copy.end(), [](auto x) { return x == 0; }));
      copy = load; b.next_round(copy, round);
      CHECK(owners(a, n) == owners(b, n));
      const auto total = std::accumulate(load.begin(), load.end(), 0.L);
      const auto target = total / workers;
      // An LP joins a worker that is at most slack*target above the lightest one (<= target).
      const auto bound = target * (1.L + slack) + *std::max_element(load.begin(), load.end());
      std::vector<unsigned> seen(n);
      for (int w = 0; w < workers; ++w) {
        long double assigned = 0;
        auto list = a.placement(w);
        for (std::size_t i = 0; i < list.size(); ++i) {
          auto lp = list[i]; ++seen[lp]; assigned += load[lp];
          CHECK(a.owner(lp) == w);
          if (i) CHECK((load[list[i-1]] > load[lp] ||
                        (load[list[i-1]] == load[lp] && list[i-1] < lp)));
        }
        CHECK(assigned <= bound);
      }
      for (lp_id_t lp = 0; lp < n; ++lp) {
        CHECK(seen[lp] == 1);
        if (!load[lp]) CHECK(a.owner(lp) == before[lp]);
      }
      const auto stable = owners(a, n);
      const auto moved = a.moved_lps();
      copy = load; a.next_round(copy, round);
      copy = load; b.next_round(copy, round);
      CHECK(owners(a, n) == stable);
      CHECK(a.moved_lps() == moved);
    }
  }
}

TEST_CASE("sticky: period loads accumulate, cursors reset each round, reassignment resets load") {
  auto c = scenario(); c.engine.resort_period = 3;
  const auto p = ContactPlan::build(c, 1);
  Scheduler s(SchedKind::Dynamic, 2, p, c.engine);
  std::vector<std::uint64_t> load(5, 0);
  load[0] = 100;
  const auto initial = owners(s, 5);
  s.next_round(load, 1);
  CHECK(load[0] == 100); CHECK(s.resorts() == 0); CHECK(owners(s, 5) == initial);
  CHECK_FALSE(s.claim(0).empty());
  s.next_round(load, 2);
  CHECK_FALSE(s.claim(0).empty());
  load[2] += 80;
  s.next_round(load, 3);
  CHECK(s.resorts() == 1); CHECK(s.owner(2) == 1); CHECK(s.moved_lps() == 1);
  CHECK(std::all_of(load.begin(), load.end(), [](auto x) { return x == 0; }));
  c.engine.resort_period = -1;
  Scheduler automatic(SchedKind::Dynamic, 2, p, c.engine);
  CHECK(automatic.period() == 3);
}

TEST_CASE("sticky: concurrent stealing claims every LP once per round under oversubscription") {
  auto c = scenario();
  const auto p = ContactPlan::build(c, 1);
  constexpr int workers = 16, rounds = 40;
  for (int chunk : {1, 4}) {
    c.engine.chunk = chunk;
    Scheduler s(SchedKind::Dynamic, workers, p, c.engine);
    std::vector<std::uint64_t> load(5);
    Barrier gate(workers, 0);
    std::vector<std::atomic<unsigned>> seen(5);
    std::atomic<unsigned> duplicates{0}, stolen{0};
    std::vector<std::thread> threads;
    for (int w = 0; w < workers; ++w) threads.emplace_back([&, w] {
      for (int round = 1; round <= rounds; ++round) {
        // Force a thief to consume a nonempty list before its owner starts.
        if (w == 0) {
          auto list = s.claim(3);
          for (auto lp : list) {
            stolen.fetch_add(1);
            if (seen[lp].fetch_add(1)) duplicates.fetch_add(1);
            load[lp] += lp + 1;
          }
        }
        gate.wait();
        for (int offset = 0; offset < workers; ++offset) {
          const int owner = (w + offset) % workers;
          for (;;) {
            auto list = s.claim(owner);
            if (list.empty()) break;
            for (auto lp : list) {
              if (seen[lp].fetch_add(1)) duplicates.fetch_add(1);
              load[lp] += lp + 1;
            }
          }
        }
        gate.wait([&] {
          for (auto& visits : seen) { if (visits.load() != 1) duplicates.fetch_add(1); visits.store(0); }
          s.next_round(load, round);
        });
      }
    });
    for (auto& thread : threads) thread.join();
    CHECK(duplicates.load() == 0); CHECK(stolen.load() > 0);
  }
}

namespace {
class RoundProbe final : public Lp {
 public:
  RoundProbe(lp_id_t id, sim_time_t l) : Lp(id, 1, l), delay(l) {}
  void handle(const Event& e, LpContext& ctx) override {
    begin(e); seen.push_back(e);
    // LP 0 sends across two ownership epochs. LP 2 has 80 initial events and
    // moves from worker 0 to worker 1 after the first drain (LP 0 has 100).
    if (id == 0 && e.a == 1) {
      Event next{}; next.a = 2;
      send(ctx, 2, e.time + delay, next);
      if (e.time == 0) { next.a = 1; send(ctx, id, delay, next); }
    }
  }
  sim_time_t delay;
  std::vector<Event> seen;
};
}
TEST_CASE("parallel sticky: arrivals survive drain and reassignment in both queue backends") {
  for (auto mode : {Mode::Direct, Mode::Memory}) for (int workers : {2, 16}) {
    auto c = scenario(); c.mode = mode;
    const auto p = ContactPlan::build(c, 1); const auto l = p.lookahead_ns();
    Options opt; opt.engine = EngineKind::Parallel; opt.store = StoreKind::OrderFree;
    opt.sched = SchedKind::Dynamic; opt.threads = workers; opt.pin = false;
    ParallelEngine engine(opt, c, p); OrderFreePairStore store(workers, {});
    std::vector<std::unique_ptr<Lp>> lps;
    for (lp_id_t id = 0; id < 5; ++id) {
      lps.push_back(std::make_unique<RoundProbe>(id, l));
      const int count = id == 0 ? 100 : id == 2 ? 80 : 1;
      for (int i = 0; i < count; ++i) {
        Event e{}; e.dst = id; e.seq = i; e.a = (id == 0 && i == 0) ? 1 : 2;
        engine.push(e);
      }
      Event future{}; future.time = 10*l; future.dst = id; future.a = 2;
      engine.push(future);
    }
    engine.run(lps, store, 3*l);
    CHECK(engine.events() == 186); CHECK(engine.windows() == 3);
    for (lp_id_t id = 0; id < 5; ++id) {
      const auto& seen = static_cast<RoundProbe&>(*lps[id]).seen;
      CHECK(seen.size() == (id == 0 ? 101 : id == 2 ? 82 : 1));
      if (id == 2) { REQUIRE(seen.size() == 82); CHECK(seen[80].time == l); CHECK(seen[81].time == 2*l); }
    }
    const auto extra = engine.extra();
    CHECK(extra["reassignments"] == 2);
    // With 2 workers LP 0 and LP 2 start on the same worker and LPT separates them. With 16
    // workers every LP already has its own worker, so the sticky LPT must not move anything.
    if (workers == 2) CHECK(extra["moved_lps"].get<unsigned>() > 0);
    else CHECK(extra["moved_lps"].get<unsigned>() == 0);
    CHECK(extra["non_owner_events"].get<std::uint64_t>() <= engine.events());
    CHECK(extra["stolen_lps"].get<std::uint64_t>() <= 5*engine.windows());
  }
}

namespace {
class VisitProbe final : public Lp {
 public:
  VisitProbe(lp_id_t id, sim_time_t l, lp_id_t signal, std::atomic<int>& released)
      : Lp(id, 1, l), delay_(l), signal_(signal), released_(released) {}
  void handle(const Event& e, LpContext& ctx) override {
    begin(e);
    const int round = static_cast<int>(e.time / delay_);
    // Both LPs start on the same owner, in different chunks. Blocking LP 0
    // forces another worker to steal one chunk, independent of launch order.
    if (id == 0) while (released_.load(std::memory_order_acquire) < round) std::this_thread::yield();
    if (id == signal_) released_.store(round, std::memory_order_release);
    times.push_back(e.time);
    send(ctx, id, e.time + delay_, Event{});
  }
  std::vector<sim_time_t> times;
 private:
  sim_time_t delay_;
  lp_id_t signal_;
  std::atomic<int>& released_;
};
}
TEST_CASE("parallel sticky: every LP handles one event per round with forced stealing and 16 workers") {
  auto c = scenario(); c.sim_time_s = .001;
  c.constellation.planes = 8; c.constellation.sats_per_plane = 16;
  c.constellation.static_ecef.reset();
  c.engine.resort_period = 100;
  const auto p = ContactPlan::build(c, 1); const auto l = p.lookahead_ns();
  constexpr int workers = 16, rounds = 8;
  const auto n = static_cast<std::size_t>(p.num_satellites() + p.num_stations());
  for (int chunk : {1, 4}) {
    c.engine.chunk = chunk;
    Scheduler s(SchedKind::Dynamic, workers, p, c.engine);
    REQUIRE(s.owner(0) == s.owner(chunk));
    std::atomic<int> released{-1};
    Options opt; opt.engine = EngineKind::Parallel; opt.store = StoreKind::OrderFree;
    opt.sched = SchedKind::Dynamic; opt.threads = workers; opt.pin = false;
    ParallelEngine engine(opt, c, p); OrderFreePairStore store(workers, {});
    std::vector<std::unique_ptr<Lp>> lps;
    for (lp_id_t id = 0; id < n; ++id) {
      lps.push_back(std::make_unique<VisitProbe>(id, l, chunk, released));
      Event initial{}; initial.dst = id; engine.push(initial);
    }
    engine.run(lps, store, rounds*l);
    CHECK(engine.events() == rounds*n); CHECK(engine.windows() == rounds);
    CHECK(engine.extra()["stolen_lps"].get<unsigned>() >= rounds);
    CHECK(engine.extra()["non_owner_events"].get<unsigned>() >= rounds);
    for (const auto& lp : lps) {
      const auto& seen = static_cast<VisitProbe&>(*lp).times;
      REQUIRE(seen.size() == rounds);
      for (int round = 0; round < rounds; ++round) CHECK(seen[round] == round*l);
    }
  }
}
