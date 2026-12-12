#include <algorithm>
#include <charconv>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <iomanip>
#include <iostream>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include "model/contact_plan.hpp"

namespace {
constexpr const char* kUsage =
    "usage: nosig-contacts --config FILE [--seed N] [--sim-time SECONDS] [--no-cache]\n"
    "  --no-cache  build fresh without reading or writing cache (for setup timings)\n";

double percentile(const std::vector<double>& sorted, double p) {
  if (sorted.empty()) return 0;
  const double index = p * (sorted.size() - 1);
  const auto lo = static_cast<std::size_t>(std::floor(index));
  const auto hi = static_cast<std::size_t>(std::ceil(index));
  return sorted[lo] + (sorted[hi] - sorted[lo]) * (index - lo);
}
}  // namespace

int main(int argc, const char* const* argv) {
  try {
    std::string path;
    std::uint64_t seed = 1;
    std::optional<double> sim_time;
    bool no_cache = false;
    for (int i = 1; i < argc; ++i) {
      const std::string arg = argv[i];
      auto value = [&]() -> std::string {
        if (++i >= argc) throw std::runtime_error(arg + ": missing value");
        return argv[i];
      };
      if (arg == "--help" || arg == "-h") {
        std::cout << kUsage;
        return 0;
      } else if (arg == "--config") {
        path = value();
      } else if (arg == "--seed") {
        const auto s = value();
        const auto parsed = std::from_chars(s.data(), s.data() + s.size(), seed);
        if (parsed.ec != std::errc{} || parsed.ptr != s.data() + s.size()) {
          throw std::runtime_error("--seed: expected an unsigned integer");
        }
      } else if (arg == "--sim-time") {
        const auto s = value();
        char* end = nullptr;
        const double t = std::strtod(s.c_str(), &end);
        if (end == s.c_str() || *end || !std::isfinite(t) || t <= 0) {
          throw std::runtime_error("--sim-time: expected positive finite seconds");
        }
        sim_time = t;
      } else if (arg == "--no-cache") {
        no_cache = true;
      } else {
        throw std::runtime_error("unknown argument: " + arg);
      }
    }
    if (path.empty()) throw std::runtime_error("--config is required");
    auto cfg = nosig::load_config(path);
    if (sim_time) cfg.sim_time_s = *sim_time;
    nosig::validate(cfg);
    const auto start = std::chrono::steady_clock::now();
    const auto plan = no_cache ? nosig::ContactPlan::build(cfg, seed) :
                                 nosig::ContactPlan::make(cfg, seed);
    const double setup_s = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    std::size_t contacts = 0, clipped = 0, starts = 0, ends = 0, set_changes = 0;
    double duration_sum_s = 0, duration_max_s = 0, visible_satellite_s = 0;
    std::vector<double> eta;
    for (int sat = 0; sat < plan.num_satellites(); ++sat) {
      for (int station = 0; station < plan.num_stations(); ++station) {
        for (const auto& interval : plan.intervals(sat, station)) {
          ++contacts;
          if (interval.begin_ns == 0 || interval.end_ns == plan.sim_time_ns()) ++clipped;
          if (interval.begin_ns > 0) ++starts;               // contact begins inside the horizon
          if (interval.end_ns < plan.sim_time_ns()) ++ends;  // contact ends inside the horizon
          const double duration = (interval.end_ns - interval.begin_ns) / 1e9;
          duration_sum_s += duration;
          duration_max_s = std::max(duration_max_s, duration);
        }
      }
      std::vector<int> previous;
      for (int step = 0; step < plan.num_steps(); ++step) {
        const auto row = plan.visible(sat, step);
        std::vector<int> current;
        for (const auto& v : row) current.push_back(static_cast<int>(v.station));
        std::sort(current.begin(), current.end());
        if (step > 0 && current != previous) ++set_changes;  // this satellite's visible station set changed
        previous = std::move(current);
        const auto dt = std::min(plan.step_ns(), plan.sim_time_ns() - step * plan.step_ns());
        visible_satellite_s += row.size() * (dt / 1e9);
        for (const auto& v : row) eta.push_back(v.eta);
      }
    }
    std::sort(eta.begin(), eta.end());
    std::cout << std::fixed << std::setprecision(6)
              << "config=" << cfg.name << " seed=" << seed << '\n'
              << "satellites=" << plan.num_satellites() << " stations=" << plan.num_stations()
              << " steps=" << plan.num_steps() << " step_s=" << plan.step_ns() / 1e9
              << " sim_time_s=" << plan.sim_time_ns() / 1e9 << '\n'
              << "plan_source=" << (plan.loaded_from_cache() ? "cache" : "fresh")
              << " plan_setup_s=" << setup_s << '\n'
              << "contacts=" << contacts << " boundary_clipped=" << clipped << '\n'
              << "topology_changes: contact_starts=" << starts << " contact_ends=" << ends
              << " satellite_visible_set_changes=" << set_changes << '\n'
              << "contact_duration_s: mean=" << (contacts ? duration_sum_s / contacts : 0)
              << " max=" << duration_max_s << " (clipped to simulation interval)\n"
              << "mean_visible_satellites_per_station="
              << visible_satellite_s / (plan.num_stations() * (plan.sim_time_ns() / 1e9)) << '\n'
              << "eta_samples=" << eta.size() << " eta_percentiles:";
    for (const int p : {0, 5, 25, 50, 75, 95, 100}) {
      std::cout << " p" << p << '=' << percentile(eta, p / 100.0);
    }
    std::cout << "\nlookahead_ns=" << plan.lookahead_ns()
              << " lookahead_ms=" << plan.lookahead_ns() / 1e6 << '\n';
    return 0;
  } catch (const std::exception& e) {
    std::cerr << "nosig-contacts: " << e.what() << '\n' << kUsage;
    return 1;
  }
}
