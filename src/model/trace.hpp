#pragma once
#include <cstdio>
#include <string>
#include <vector>
#include "model/contact_plan.hpp"
#include "engine/event.hpp"
#include "store/pair_state.hpp"
namespace nosig {
// Streaming trace: bounded memory, including event bins. Serial events arrive in time order.
class Trace {
 public:
  Trace(const std::string& dir, const Config&, const ContactPlan&, std::uint64_t seed);
  ~Trace();
  Trace(const Trace&) = delete;
  Trace& operator=(const Trace&) = delete;
  void op(sim_time_t time, lp_id_t lp, const char* op, std::uint64_t uid,
          std::uint64_t uid2 = 0, std::uint64_t uid3 = 0);
  void event(const Event&);
  void observation(std::uint64_t uid, const Observation&);
  void naive(std::uint64_t uid, lp_id_t lp, sim_time_t time, double fidelity);
  void close(); // verifies gzip exit status; destructor cleans up on exceptions
 private:
  void flush_bin();
  void flush_window();
  FILE *ops_ = nullptr, *bins_ = nullptr, *obs_ = nullptr, *naive_ = nullptr, *windows_ = nullptr;
  sim_time_t bin_ns_, max_ops_ns_, current_bin_ = -1;
  std::vector<std::uint64_t> bin_counts_, window_counts_;
  sim_time_t lookahead_ns_, current_window_ = -1;
};
} // namespace nosig
