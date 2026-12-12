#include "model/world.hpp"
#include "model/satellite_lp.hpp"
#include "model/station_lp.hpp"
namespace nosig {
World::World(const Config& c, const ContactPlan& p, std::uint64_t seed, LpContext& ctx) {
  lps.reserve(c.num_satellites() + c.num_stations());
  for (int i = 0; i < c.num_satellites(); ++i) lps.push_back(std::make_unique<SatelliteLP>(i, seed, c, p, ctx));
  for (int i = 0; i < c.num_stations(); ++i) lps.push_back(std::make_unique<StationLP>(c.num_satellites()+i, seed, i, c, p));
}
std::vector<LpCounters> World::counters() const {
  std::vector<LpCounters> c; c.reserve(lps.size());
  for (const auto& lp : lps) c.push_back(lp->counters);
  return c;
}
} // namespace nosig
