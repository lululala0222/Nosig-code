#pragma once
#include <vector>
#include "engine/lp.hpp"
#include "model/memory_index.hpp"
#include "model/contact_plan.hpp"
namespace nosig {
class StationLP final : public Lp {
 public:
  StationLP(lp_id_t, std::uint64_t seed, int station_index, const Config&, const ContactPlan&);
  void handle(const Event&, LpContext&) override;
  bool is_hub() const { return hub_; }
 private:
  struct Slot {
    QubitRef handle;
    std::uint64_t uid = 0, generation = 0;
    lp_id_t partner = kNoLp;
    sim_time_t stored_at = 0;
    bool busy = false;
  };
  LocalOp measurement();
  bool try_swap(std::size_t n, LpContext&);
  const Config& config_;
  const ContactPlan& plan_;
  int index_;
  bool hub_;
  sim_time_t cutoff_delay_;
  std::vector<Slot> slots_;
  MemoryIndex memory_;
  std::uint64_t pair_counter_ = 0;
};
} // namespace nosig
