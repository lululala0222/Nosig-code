// Exact t=0 geometry and pairing export for the external SeQUeNCe adapter.
#include <algorithm>
#include <iostream>
#include <stdexcept>
#include <vector>
#include "core/rng.hpp"
#include "model/contact_plan.hpp"

int main(int argc, char** argv) {
  try {
    if (argc != 3) throw std::runtime_error("usage: nosig-snapshot CONFIG SEED");
    const auto c = nosig::load_config(argv[1]);
    std::size_t used = 0;
    const std::string seed_arg = argv[2];
    if (seed_arg.empty() || seed_arg.front() == '-') throw std::runtime_error("invalid seed");
    const auto seed = std::stoull(seed_arg, &used);
    if (used != seed_arg.size()) throw std::runtime_error("invalid seed");
    const auto plan = nosig::ContactPlan::build(c, seed);
    nlohmann::json out{{"config", nosig::to_json(c)}, {"config_hash", nosig::config_hash(c)},
                       {"seed", seed}, {"lookahead_ns", plan.lookahead_ns()},
                       {"stations", nlohmann::json::array()},
                       {"visible", nlohmann::json::array()}, {"chains", nlohmann::json::array()}};
    for (int i = 0; i < plan.num_stations(); ++i) {
      const auto& s = plan.stations()[i];
      out["stations"].push_back({{"id", i}, {"lp", plan.num_satellites()+i},
          {"lat_deg", s.lat_deg}, {"lon_deg", s.lon_deg}, {"region", s.region},
          {"index_in_region", s.index_in_region}});
    }
    out["fiber_delay_ns"] = nlohmann::json::array();
    for (int a = 0; a < plan.num_stations(); ++a) {
      auto row = nlohmann::json::array();
      for (int b = 0; b < plan.num_stations(); ++b) row.push_back(plan.fiber_delay_ns(a, b));
      out["fiber_delay_ns"].push_back(row);
    }
    // Match SatelliteLP::handle(ContactStep) including each LP's independent RNG
    // and the order of both Fisher-Yates shuffles. No emission draw precedes them.
    for (int sat = 0; sat < plan.num_satellites(); ++sat) {
      nosig::Rng rng(seed, sat);
      std::vector<nosig::Visible> hubs, leaves;
      for (const auto& v : plan.visible(sat, 0)) {
        out["visible"].push_back({{"satellite", sat}, {"station", v.station},
                                 {"eta", v.eta}, {"slant_m", v.slant_m}});
        if (c.mode == nosig::Mode::Direct || plan.stations()[v.station].index_in_region % 2 == 0)
          hubs.push_back(v);
        else leaves.push_back(v);
      }
      auto shuffle = [&](auto& v) {
        for (auto n = v.size(); n > 1; --n) {
          const auto j = rng.below(n);
          std::swap(v[n-1], v[j]);
        }
      };
      shuffle(hubs);
      if (c.mode == nosig::Mode::Memory) shuffle(leaves);
      const auto n = c.mode == nosig::Mode::Direct ? hubs.size()/2 : (hubs.empty() ? 0 : leaves.size());
      for (std::size_t i = 0; i < std::min<std::size_t>(c.source.pairs_per_sat, n); ++i) {
        const auto a = c.mode == nosig::Mode::Direct ? hubs[2*i] : hubs[0];
        const auto b = c.mode == nosig::Mode::Direct ? hubs[2*i+1] : leaves[i];
        out["chains"].push_back({{"satellite", sat}, {"chain", i}, {"a", a.station}, {"b", b.station},
            {"eta_a", a.eta}, {"eta_b", b.eta}, {"slant_a_m", a.slant_m}, {"slant_b_m", b.slant_m},
            {"delay_a_ns", plan.photon_delay_ns(a.slant_m)}, {"delay_b_ns", plan.photon_delay_ns(b.slant_m)},
            {"coincidence_rate_hz", c.source.rate_hz*a.eta*b.eta}});
      }
    }
    std::cout << out.dump(2) << '\n';
  } catch (const std::exception& e) {
    std::cerr << "nosig-snapshot: " << e.what() << '\n';
    return 1;
  }
}
