// Regression test for a review finding: free states must flow back from workers that only
// release to workers that only allocate, so memory stays bounded under a static placement.
#include <doctest/doctest.h>

#include <cstdint>
#include <vector>

#include "store/orderfree_store.hpp"

using namespace nosig;

TEST_CASE("orderfree store: one worker allocates, another releases; memory stays bounded") {
  OrderFreePairStore store(2, StoreParams{});
  const int per_round = 8192;
  std::vector<PairState*> pairs;
  std::uint64_t uid = 0;
  for (int round = 0; round < 40; ++round) {
    pairs.clear();
    for (int i = 0; i < per_round; ++i) pairs.push_back(store.create_pair(0, 7, ++uid, 0.9, 0));
    for (PairState* p : pairs) {  // worker 1 retires both ends (owner 7 measures them)
      LocalOp op;
      op.measure = true;
      op.u_measure = 0.5;
      store.apply(1, QubitRef{p, 0}, 7, 1, op);
      store.apply(1, QubitRef{p, 1}, 7, 1, op);
    }
    store.barrier_phase(0);
    store.barrier_phase(1);
    REQUIRE(store.live_pairs() == 0);
  }
  CHECK(store.totals().finalized == static_cast<std::uint64_t>(40) * per_round);
  // Steady state needs about one round of pairs plus the retention targets; without the fix
  // the store kept allocating about 6,000 new states every round.
  CHECK(store.allocated_states() < 3u * per_round);
}
