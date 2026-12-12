#include <doctest/doctest.h>
#include <array>
#include <atomic>
#include <memory>
#include <thread>
#include <vector>
#include "engine/barrier.hpp"
#include "store/orderfree_store.hpp"

using namespace nosig;
namespace {
struct Chain {
  PairState *p = nullptr, *q = nullptr, *r = nullptr;
  std::atomic<int> first{-1}, second{-1};
};
}
TEST_CASE("orderfree store: eight owners contend through two forwarding links and finalization") {
  constexpr int threads = 8, chains = 128, rounds = 12;
  OrderFreePairStore store(threads, {.02, true});
  Barrier barrier(threads, 0);
  auto work = std::make_unique<Chain[]>(2 * chains);
  std::vector<std::thread> workers;
  for (int w = 0; w < threads; ++w) workers.emplace_back([&, w] {
    const int base = (w / 4) * 4;
    const int role = w % 4;
    for (int round = 0; round < rounds; ++round) {
      if (role == 0) for (int i = 0; i < chains; ++i) {
        auto& s = work[(w / 4) * chains + i];
        s.first.store(-1); s.second.store(-1);
        const auto uid = static_cast<std::uint64_t>(round * 2 * chains + (w / 4) * chains + i) * 5;
        s.p = store.create_pair(w, base, uid, .98, 0);
        s.q = store.create_pair(w, base, uid + 1, .98, 0);
        s.r = store.create_pair(w, base + 2, uid + 2, .98, 0);
        LocalOp acquire; acquire.acquire = true; acquire.to_memory = true;
        store.apply(w, {s.p, 0}, base + 1, 0, acquire);
        store.apply(w, {s.q, 1}, base + 2, 0, acquire);
        store.apply(w, {s.r, 1}, base + 3, 0, acquire);
      }
      barrier.wait();
      for (int i = 0; i < chains; ++i) {
        auto& s = work[(w / 4) * chains + i];
        const auto uid = static_cast<std::uint64_t>(round * 2 * chains + (w / 4) * chains + i) * 5;
        if (role == 0) {
          s.first.store(store.bsm(w, {s.p, 1}, {s.q, 0}, base, 10, .25, uid + 3));
        } else if (role == 1) {
          for (int j = 0; j < 16; ++j) store.apply(w, {s.p, 0}, w, 20 + j, {});
          while (s.second.load() < 0) cpu_relax();
          LocalOp done; done.deliver = true; done.measure = true; done.u_measure = .2;
          store.apply(w, {s.p, 0}, w, 100, done); // follows P -> merged -> merged
        } else if (role == 2) {
          int outcome;
          while ((outcome = s.first.load()) < 0) cpu_relax();
          LocalOp correct; correct.correct = true; correct.bsm_outcome = outcome;
          store.apply(w, {s.q, 1}, w, 40, correct);
          s.second.store(store.bsm(w, {s.q, 1}, {s.r, 0}, w, 50, .75, uid + 4));
        } else {
          for (int j = 0; j < 16; ++j) store.apply(w, {s.r, 1}, w, 20 + j, {});
          int outcome;
          while ((outcome = s.second.load()) < 0) cpu_relax();
          LocalOp done; done.correct = true; done.bsm_outcome = outcome;
          done.deliver = true; done.measure = true; done.u_measure = .8;
          store.apply(w, {s.r, 1}, w, 101, done);
        }
      }
      barrier.wait();
      store.barrier_phase(w); // finalizations on different workers reclaimed concurrently
      barrier.wait();
    }
  });
  for (auto& worker : workers) worker.join();
  CHECK(store.live_pairs() == 0);
  CHECK(store.totals().finalized == 2 * chains * rounds);
  CHECK(store.totals().delivered_both == 2 * chains * rounds);
  CHECK(store.lock_stats().acquisitions > 100000);
}
