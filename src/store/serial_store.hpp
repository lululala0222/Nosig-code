#pragma once
#include "store/pair_pool.hpp"
#include "store/pair_store.hpp"
namespace nosig {
class Trace;
class SerialPairStore final : public PairStore {
 public:
  explicit SerialPairStore(StoreParams params, Trace* trace = nullptr, bool defer = false) : defer_(defer), params_(params), trace_(trace) {}
  PairState* create_pair(int, lp_id_t owner, std::uint64_t uid, double f0, sim_time_t now) override;
  LocalResult apply(int, QubitRef, lp_id_t caller, sim_time_t now, const LocalOp&) override;
  int bsm(int, QubitRef a, QubitRef b, lp_id_t caller, sim_time_t now, double u, std::uint64_t uid) override;
  ObsTotals totals() const override { return totals_; }
  std::uint64_t live_pairs() const override { return pool_.live(); }
  void barrier_phase(int) override;
  double observe_s() const { return observe_s_; }
  std::uint64_t released_states() const { return released_; }
 private:
  void finalize(PairState*);
  void release_tree(PairState*);
  bool defer_;
  std::vector<PairState*> finalized_;
  StoreParams params_;
  Trace* trace_;
  PairPool pool_;
  ObsTotals totals_;
  double observe_s_ = 0;
  std::uint64_t observations_ = 0;
  std::uint64_t released_ = 0;
};
} // namespace nosig
