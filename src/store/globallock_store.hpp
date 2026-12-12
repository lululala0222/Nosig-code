#pragma once
#include <mutex>
#include <vector>
#include "core/instrument.hpp"
#include "store/serial_store.hpp"
namespace nosig {
// One global mutex serializes the same pair_ops used by every other store.
class GlobalLockPairStore final : public PairStore {
 public:
  GlobalLockPairStore(int workers, StoreParams p) : store_(p,nullptr,true), waits_(workers) {}
  PairState* create_pair(int w, lp_id_t owner, std::uint64_t uid, double f0, sim_time_t now) override {
    const auto t = waits_[w].begin(); std::unique_lock lock(mutex_); waits_[w].end(t);
    return store_.create_pair(w,owner,uid,f0,now);
  }
  LocalResult apply(int w, QubitRef q, lp_id_t caller, sim_time_t now, const LocalOp& op) override {
    const auto t = waits_[w].begin(); std::unique_lock lock(mutex_); waits_[w].end(t);
    return store_.apply(w,q,caller,now,op);
  }
  int bsm(int w, QubitRef a, QubitRef b, lp_id_t caller, sim_time_t now, double u, std::uint64_t uid) override {
    const auto t = waits_[w].begin(); std::unique_lock lock(mutex_); waits_[w].end(t);
    return store_.bsm(w,a,b,caller,now,u,uid);
  }
  void barrier_phase(int w) override { if (w==0) { std::lock_guard lock(mutex_); store_.barrier_phase(w); } }
  ObsTotals totals() const override { return store_.totals(); }
  std::uint64_t live_pairs() const override { return store_.live_pairs(); }
  double wait_s(int w) const override { return waits_[w].seconds; }
 private:
  std::mutex mutex_;
  SerialPairStore store_;
  struct alignas(64) Sample : WaitSample {};
  std::vector<Sample> waits_;
};
} // namespace nosig
