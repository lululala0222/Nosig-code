#pragma once
#include "store/pair_state.hpp"
#include <nlohmann/json.hpp>
namespace nosig {
struct ObsTotals {
  std::uint64_t finalized = 0, sifted_bits = 0, sifted_errors = 0;
  std::uint64_t delivered_pairs = 0, delivered_both = 0;
  double fidelity_sum = 0;
};
class PairStore {
 public:
  virtual ~PairStore() = default;
  virtual PairState* create_pair(int worker, lp_id_t owner, std::uint64_t uid, double f0, sim_time_t now) = 0;
  // Placement hint only: the creator still owns both qubits until photon arrival.
  // Memory-mode sources pass the hub, so the pairs in a hub's BSM share a manager.
  virtual PairState* create_pair_near(int worker, lp_id_t owner, std::uint64_t uid,
                                    double f0, sim_time_t now, lp_id_t) {
    return create_pair(worker, owner, uid, f0, now);
  }
  virtual LocalResult apply(int worker, QubitRef q, lp_id_t caller, sim_time_t now, const LocalOp& op) = 0;
  virtual int bsm(int worker, QubitRef a, QubitRef b, lp_id_t caller, sim_time_t now, double u, std::uint64_t uid) = 0;
  virtual void barrier_phase(int) {}
  virtual double wait_s(int) const { return 0; }
  virtual nlohmann::json instrumentation() const { return nlohmann::json::object(); }
  virtual ObsTotals totals() const = 0;
  virtual std::uint64_t live_pairs() const = 0;
};
} // namespace nosig
