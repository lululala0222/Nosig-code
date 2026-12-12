#include "store/orderfree_store.hpp"

#include <cassert>
#include <functional>
#include "core/perf_profile.hpp"

namespace nosig {

namespace {
constexpr std::size_t kSlab = 1024;               // states added when a worker's pool grows
constexpr std::size_t kDepotBatch = 2048;         // states a worker takes from the depot at once
constexpr std::size_t kFreeRetain = 2 * kDepotBatch;   // free states a worker keeps for itself
}  // namespace

OrderFreePairStore::OrderFreePairStore(int workers, const StoreParams& params)
    : params_(params), workers_(static_cast<std::size_t>(workers)) {
  for (Worker& w : workers_) {
    w.free_count = kSlab;  // PairPool's constructor allocates the first slab
    w.finalized.reserve(4096);
    w.scratch.reserve(16);
  }
  depot_.reserve(1u << 10);
}

// ---- allocation -----------------------------------------------------------------------

PairState* OrderFreePairStore::allocate(Worker& w) {
  NOSIG_PERF_SCOPE(Allocate);
  if (!w.pool.has_free()) {
    if (w.surplus_count != 0) {
      // Own surplus first: it is the memory this worker released most recently.
      w.pool.give_free_chain(w.surplus_head, w.surplus_tail);
      w.free_count += w.surplus_count;
      w.surplus_head = w.surplus_tail = nullptr;
      w.surplus_count = 0;
    } else {
      // Refill from the depot before growing: memory released by other workers is reused.
      Batch b{nullptr, nullptr, 0};
      {
        std::lock_guard<std::mutex> guard(depot_mutex_);
        if (!depot_.empty()) {
          b = depot_.back();
          depot_.pop_back();
        }
      }
      if (b.count != 0) {
        w.pool.give_free_chain(b.head, b.tail);
        w.free_count += b.count;
      }
    }
  }
  if (!w.pool.has_free()) {  // allocate_uncounted() grows by one slab
    w.free_count += kSlab;
    ++w.slabs;
  }
  --w.free_count;
  ++w.allocated;
  return w.pool.allocate_uncounted();
}

void OrderFreePairStore::release_tree(Worker& w, PairState* root) {
  NOSIG_PERF_SCOPE(Release);
  w.scratch.clear();
  w.scratch.push_back(root);
  while (!w.scratch.empty()) {
    PairState* s = w.scratch.back();
    w.scratch.pop_back();
    if (s->parent[0]) w.scratch.push_back(s->parent[0]);
    if (s->parent[1]) w.scratch.push_back(s->parent[1]);
    --w.allocated;
    if (w.free_count < kFreeRetain) {
      w.pool.give_free(s);  // LIFO: reused first, while it is still in this core's cache
      ++w.free_count;
      continue;
    }
    // Beyond the retention target the state joins the surplus chain; a full chain goes to
    // the depot as one batch. A worker that only releases (stations under a static or sticky
    // placement) therefore keeps at most kFreeRetain + kDepotBatch free states.
    s->next_free = w.surplus_head;
    if (!w.surplus_head) w.surplus_tail = s;
    w.surplus_head = s;
    if (++w.surplus_count == kDepotBatch) {
      const Batch b{w.surplus_head, w.surplus_tail, w.surplus_count};
      w.surplus_head = w.surplus_tail = nullptr;
      w.surplus_count = 0;
      std::lock_guard<std::mutex> guard(depot_mutex_);
      depot_.push_back(b);
    }
  }
}

// ---- locking --------------------------------------------------------------------------

void OrderFreePairStore::lock_counted(Worker& w, PairState* s) {
  NOSIG_PERF_SCOPE(Lock);
  const auto sample = w.wait.begin();
  ++w.locks.acquisitions;
  if (!s->lock.try_lock()) {
    ++w.locks.contended;
    s->lock.lock();
  }
  w.wait.end(sample);
}

// Locks the state where the qubit lives now and returns it (with the qubit's index there).
// `forward` is read under the lock of the state it belongs to: a BSM sets it while holding
// that lock, so we either see the pair before the BSM (and the BSM waits for us), or after
// it (and we move on to the merged state).
QubitRef OrderFreePairStore::lock_live(Worker& w, QubitRef q) {
  NOSIG_PERF_SCOPE(LockLive);
  for (;;) {
    lock_counted(w, q.pair);
    PairState* const next = q.pair->forward.load();
    if (next == nullptr) return q;
    const std::uint8_t next_qubit = q.pair->forward_qubit;
    q.pair->lock.unlock();
    q.pair = next;
    q.qubit = next_qubit;
  }
}

// ---- operations -----------------------------------------------------------------------

PairState* OrderFreePairStore::create_pair(int worker, lp_id_t owner, std::uint64_t uid, double f0,
                                           sim_time_t now) {
  NOSIG_PERF_SCOPE(Create);
  Worker& w = workers_[static_cast<std::size_t>(worker)];
  PairState* s = allocate(w);  // not shared yet: no lock needed
  s->uid = uid;
  s->rho = werner(f0);
  for (Endpoint& e : s->ep) {
    e.owner = owner;
    e.last_update = now;
  }
  return s;
}

LocalResult OrderFreePairStore::apply(int worker, QubitRef q, lp_id_t caller, sim_time_t now,
                                      const LocalOp& op) {
  NOSIG_PERF_SCOPE(Apply);
  Worker& w = workers_[static_cast<std::size_t>(worker)];
  const QubitRef live = lock_live(w, q);
  const LocalResult r = [&] {
    NOSIG_PERF_SCOPE(LocalOp);
    return pair_ops::apply_local(*live.pair, live.qubit, caller, now, op, params_);
  }();
  live.pair->lock.unlock();
  // Retire-and-defer: the observation of a finalized pair waits for the barrier.
  if (r.finalized) w.finalized.push_back(live.pair);
  return r;
}

int OrderFreePairStore::bsm(int worker, QubitRef a, QubitRef b, lp_id_t caller, sim_time_t now,
                            double u, std::uint64_t uid) {
  NOSIG_PERF_SCOPE(Bsm);
  Worker& w = workers_[static_cast<std::size_t>(worker)];
  PairState* merged = allocate(w);
  merged->uid = uid;  // everything except what bsm_merge writes is set before publication

  for (;;) {
    // Find the live states without locks, lock both in ascending address order (no
    // deadlock: every other operation holds one pair lock at a time), then check that
    // neither was forwarded in between; if one was, start over.
    a = resolve(a);
    b = resolve(b);
    assert(a.pair != b.pair);
    // std::less gives a total order on pointers into different slabs; built-in < need not.
    const bool a_first = std::less<PairState*>()(a.pair, b.pair);
    PairState* first = a_first ? a.pair : b.pair;
    PairState* second = a_first ? b.pair : a.pair;
    lock_counted(w, first);
    lock_counted(w, second);
    if (a.pair->forward.load() == nullptr && b.pair->forward.load() == nullptr) break;
    second->lock.unlock();
    first->lock.unlock();
    ++w.locks.bsm_retries;
  }
  const pair_ops::BsmOutput out = [&] {
    NOSIG_PERF_SCOPE(Merge);
    return pair_ops::bsm_merge(*a.pair, a.qubit, *b.pair, b.qubit, *merged, caller, now, u, params_);
  }();
  // After bsm_merge the merged state is reachable by the outer owners; it is not touched
  // here again.
  a.pair->lock.unlock();
  b.pair->lock.unlock();
  if (out.finalized) w.finalized.push_back(merged);
  return out.outcome;
}

// ---- barrier --------------------------------------------------------------------------

void OrderFreePairStore::barrier_phase(int worker) {
  Worker& w = workers_[static_cast<std::size_t>(worker)];
  for (PairState* s : w.finalized) {
    const Observation o = pair_ops::observe(*s);
    ++w.totals.finalized;
    w.totals.sifted_bits += o.sifted ? 1 : 0;
    w.totals.sifted_errors += o.error ? 1 : 0;
    if (o.delivered) {
      ++w.totals.delivered_pairs;
      w.totals.delivered_both += o.delivered_both ? 1 : 0;
      w.totals.fidelity_sum += o.fidelity;
    }
    release_tree(w, s);
  }
  w.finalized.clear();
}

ObsTotals OrderFreePairStore::totals() const {
  ObsTotals t;
  for (const Worker& w : workers_) {
    t.finalized += w.totals.finalized;
    t.sifted_bits += w.totals.sifted_bits;
    t.sifted_errors += w.totals.sifted_errors;
    t.delivered_pairs += w.totals.delivered_pairs;
    t.delivered_both += w.totals.delivered_both;
    t.fidelity_sum += w.totals.fidelity_sum;
  }
  return t;
}

std::uint64_t OrderFreePairStore::live_pairs() const {
  std::int64_t n = 0;
  for (const Worker& w : workers_) n += w.allocated;
  return static_cast<std::uint64_t>(n);
}

std::uint64_t OrderFreePairStore::allocated_states() const {
  std::uint64_t n = 0;
  for (const Worker& w : workers_) n += w.slabs * kSlab;
  return n;
}

OrderFreePairStore::LockStats OrderFreePairStore::lock_stats() const {
  LockStats t;
  for (const Worker& w : workers_) {
    t.acquisitions += w.locks.acquisitions;
    t.contended += w.locks.contended;
    t.bsm_retries += w.locks.bsm_retries;
  }
  return t;
}

nlohmann::json OrderFreePairStore::instrumentation() const {
  const auto s = lock_stats();
  nlohmann::json samples = nlohmann::json::array();
  for (const auto& w : workers_)
    samples.push_back({{"calls",w.wait.calls},{"samples",w.wait.samples},{"unclamped_s",w.wait.seconds}});
  return {{"wait_samples",samples},
          {"lock_stats", {{"acquisitions",s.acquisitions},{"contended",s.contended},{"bsm_retries",s.bsm_retries}}}};
}
}  // namespace nosig
