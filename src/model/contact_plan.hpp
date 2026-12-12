// Immutable contact samples. Hot visible(sat, step) queries return a flat CSR row.
#pragma once

#include <cstdint>
#include <filesystem>
#include <span>
#include <string>
#include <vector>

#include "core/types.hpp"
#include "model/geometry.hpp"

namespace nosig {

struct Visible { std::uint32_t station; double eta; double slant_m; };
// Maximal sampled visibility interval, clipped to [0, sim_time). End is exclusive.
struct ContactInterval { sim_time_t begin_ns, end_ns; };

class ContactPlan {
 public:
  static ContactPlan make(const Config&, std::uint64_t seed);
  // Always build fresh, without reading/writing the cache (tests and setup timings).
  static ContactPlan build(const Config&, std::uint64_t seed);
  int num_satellites() const { return satellites_; }
  int num_stations() const { return static_cast<int>(stations_.size()); }
  int num_steps() const { return steps_; }
  sim_time_t step_ns() const { return step_ns_; }
  sim_time_t sim_time_ns() const { return end_ns_; }
  std::span<const Visible> visible(int sat, int step) const;
  const std::vector<Station>& stations() const { return stations_; }
  double station_distance_m(int a, int b) const;
  // Physical great-circle delay in either mode; a == b gives zero (no channel).
  // The lookahead bound covers distinct fiber links only in memory mode, since direct
  // mode has no station-to-station events (PLAN P2 item 4).
  sim_time_t fiber_delay_ns(int a, int b) const;
  static sim_time_t photon_delay_ns(double slant_m);
  sim_time_t lookahead_ns() const { return lookahead_ns_; }
  std::span<const ContactInterval> intervals(int sat, int station) const;

  // Key contains ONLY constellation, ground, contact, channel, sim_time_s and seed.
  static std::string cache_key(const Config&, std::uint64_t seed);
  static std::filesystem::path cache_path(const Config&, std::uint64_t seed);
  bool loaded_from_cache() const { return cached_; }

 private:
  static ContactPlan setup(const Config&, std::uint64_t seed);
  void sample(const Config&, std::uint64_t seed);
  void finish();
  bool load_cache(const std::filesystem::path&, const std::string& identity, const Config&);
  void save_cache(const std::filesystem::path&, const std::string& identity) const;
  std::size_t pair_index(int sat, int station) const;

  int satellites_ = 0, steps_ = 0;
  sim_time_t step_ns_ = 0, end_ns_ = 0, lookahead_ns_ = 0;
  double n_fiber_ = 0;
  bool cached_ = false;
  std::vector<Station> stations_;
  std::vector<double> distances_;  // symmetric station matrix, meters
  std::vector<std::uint64_t> offsets_;  // satellite-major, then step
  std::vector<Visible> visible_;
  std::vector<std::uint64_t> interval_offsets_;  // satellite-major, then station
  std::vector<ContactInterval> intervals_;
};

}  // namespace nosig
