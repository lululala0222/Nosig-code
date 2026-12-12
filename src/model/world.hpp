#pragma once
#include <memory>
#include <vector>
#include "engine/lp.hpp"
#include "model/contact_plan.hpp"
namespace nosig {
class World {
 public:
  World(const Config&, const ContactPlan&, std::uint64_t seed, LpContext&);
  std::vector<std::unique_ptr<Lp>> lps;
  std::vector<LpCounters> counters() const;
};
} // namespace nosig
