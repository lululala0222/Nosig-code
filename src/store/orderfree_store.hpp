// The order-free pair store (the paper's design): all pair states live in shared memory and
// every LP operates on them directly, under one spinlock per pair. There is no manager
// thread, no request queue, no ordering of operations across LPs and no home for a state:
// by the commutation theorem, atomicity of each operation is all that is needed.
//
// Thread model (parallel engine):
//   phase A  any worker may call create_pair / apply / bsm, for the LP it is running;
//   phase B  worker w calls barrier_phase(w): deferred observations and reclamation.
// `worker` selects per-worker pools and accumulators; it never affects results.
#pragma once

#include <cstdint>
#include <mutex>
#include <vector>

#include "store/pair_pool.hpp"
#include "core/instrument.hpp"
#include "store/pair_store.hpp"

namespace nosig {

class OrderFreePairStore final : public PairStore {
 public:
  OrderFreePairStore(int workers, const StoreParams& params);

  PairState* create_pair(int worker, lp_id_t owner, std::uint64_t uid, double f0,
                         sim_time_t now) override;
  LocalResult apply(int worker, QubitRef q, lp_id_t caller, sim_time_t now,
                    const LocalOp& op) override;
  int bsm(int worker, QubitRef a, QubitRef b, lp_id_t caller, sim_time_t now, double u,
          std::uint64_t uid) override;

  // Phase B, worker `worker` only: evaluate the deferred observation of every pair this
  // worker finalized in phase A (retire-and-defer), then release those pairs and the states
  // that were merged into them. Safe because no handle to a finalized pair is dereferenced
  // again and no other thread runs store operations between the two barriers.
  void barrier_phase(int worker) override;
  double wait_s(int w) const override { return workers_[w].wait.seconds; }
  nlohmann::json instrumentation() const override;

  ObsTotals totals() const override;
  std::uint64_t live_pairs() const override;

  // Contention statistics, summed over workers (for the time breakdown).
  struct LockStats {
    std::uint64_t acquisitions = 0;
    std::uint64_t contended = 0;   // acquisitions that did not succeed at the first try
    std::uint64_t bsm_retries = 0; // a BSM found one of its states forwarded after locking
  };
  LockStats lock_stats() const;

  // States ever obtained from the allocator (slab growth), over all workers: memory footprint.
  std::uint64_t allocated_states() const;

 private:
  struct alignas(64) Worker {
    PairPool pool{1024};
    std::vector<PairState*> finalized;  // pairs finalized by this worker in the current round
    std::vector<PairState*> scratch;    // tree walk during release
    ObsTotals totals;
    LockStats locks;
    WaitSample wait;
    std::int64_t allocated = 0;         // allocations minus releases done by this worker
    std::size_t free_count = 0;         // states in this worker's free list
    // Surplus free states beyond the retention target, collected as one chain so that a
    // full batch moves to the depot in O(1) (no walk over cold states).
    PairState* surplus_head = nullptr;
    PairState* surplus_tail = nullptr;
    std::size_t surplus_count = 0;
    std::uint64_t slabs = 1;            // slabs this worker's pool has allocated
  };

  PairState* allocate(Worker& w);
  void release_tree(Worker& w, PairState* root);
  void lock_counted(Worker& w, PairState* s);
  QubitRef lock_live(Worker& w, QubitRef q);

  StoreParams params_;
  std::vector<Worker> workers_;
  // Free states travel from workers that mostly release (stations) to workers that mostly
  // allocate (satellites) through this depot, as whole chains of kDepotBatch states. Moving a
  // batch is amortized O(1) under the mutex (the record vector may grow): only the batch record is copied, and the receiver splices
  // the chain by writing one pointer. Touched only when a worker's surplus chain is full
  // (release, at a barrier) or when its own free list is empty (allocation).
  struct Batch {
    PairState* head;
    PairState* tail;
    std::size_t count;
  };
  std::mutex depot_mutex_;
  std::vector<Batch> depot_;
};

}  // namespace nosig
