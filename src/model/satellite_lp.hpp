#pragma once
#include <vector>
#include "engine/lp.hpp"
#include "model/contact_plan.hpp"
namespace nosig {
class SatelliteLP final : public Lp {
 public:
  SatelliteLP(lp_id_t, std::uint64_t seed, const Config&, const ContactPlan&, LpContext&);
  void handle(const Event&, LpContext&) override;
 private:
  struct Chain { std::uint32_t a, b; double rate; sim_time_t delay_a, delay_b; };
  void next_emit(std::size_t i, LpContext&);
  void shuffle(std::vector<Visible>&);
  const Config& config_;
  const ContactPlan& plan_;
  std::vector<Visible> hubs_, leaves_;
  std::vector<Chain> chains_;
  sim_time_t step_end_ = 0;
  std::uint64_t generation_ = 0, pair_counter_ = 0;
};
} // namespace nosig
