// Basic types shared by every module.
#pragma once

#include <cstdint>
#include <limits>

namespace nosig {

// Simulation time: signed 64-bit nanoseconds. Never use double for event times.
using sim_time_t = std::int64_t;
inline constexpr sim_time_t kNsPerSec = 1'000'000'000;
inline constexpr sim_time_t kNsPerMs = 1'000'000;
inline constexpr sim_time_t kTimeNever = std::numeric_limits<sim_time_t>::max();

// Logical process id: dense index, satellites first, then ground stations.
using lp_id_t = std::uint32_t;
inline constexpr lp_id_t kNoLp = std::numeric_limits<lp_id_t>::max();

// Physical constants (SI). Model parameters come from the config, not from here.
inline constexpr double kSpeedOfLight = 299'792'458.0;  // m/s

// Seconds (double, config side) to nanoseconds, rounded to nearest.
constexpr sim_time_t seconds_to_ns(double s) {
  const double ns = s * 1e9;
  return static_cast<sim_time_t>(ns >= 0 ? ns + 0.5 : ns - 0.5);
}

}  // namespace nosig
