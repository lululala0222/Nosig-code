#pragma once

#include <atomic>
#include <span>
#include <string>
#include <vector>

#include "core/options.hpp"
#include "model/contact_plan.hpp"

namespace nosig {

// Placement/owners change only in barrier B, after all outboxes have drained.
// Relaxed claim cursors select disjoint entries between barriers.
class Scheduler {
 public:
  Scheduler(SchedKind, int workers, const ContactPlan&, const EngineConfig&,
            const std::string& oracle_load = "");
  // list_owner selects a sticky list; dynamic-claim retains the global cursor.
  std::span<const lp_id_t> claim(int list_owner = -1);
  std::span<const lp_id_t> placement(int worker) const { return placement_[worker]; }
  bool sticky() const { return kind_ == SchedKind::Dynamic; }
  bool dynamic() const { return sticky() || kind_ == SchedKind::DynamicClaim; }
  int owner(lp_id_t lp) const { return owner_[lp]; }
  // Sticky load accumulates in phase A across a period and is reset on reassignment.
  void next_round(std::span<std::uint64_t> load, std::uint64_t completed_rounds);
  std::uint64_t moved_lps() const { return moved_lps_; }
  double slack() const { return slack_; }
  std::uint64_t resorts() const { return resorts_; }
  int period() const { return period_; }
  int chunk() const { return static_cast<int>(chunk_); }

 private:
  SchedKind kind_;
  int period_;
  std::size_t chunk_;
  std::vector<lp_id_t> order_;
  std::vector<std::vector<lp_id_t>> placement_;
  std::vector<int> owner_;
  struct alignas(64) Cursor { std::atomic<std::size_t> next{0}; };
  static_assert(sizeof(Cursor) == 64);
  std::vector<Cursor> cursors_;
  std::vector<long double> assigned_load_;
  double slack_;
  std::uint64_t moved_lps_ = 0;
  alignas(64) std::atomic<std::size_t> next_{0};
  std::uint64_t resorts_ = 0;
};

}  // namespace nosig
