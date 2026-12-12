#include <doctest/doctest.h>

#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <limits>
#include <optional>
#include <string>
#include <thread>
#include <vector>

#include "model/contact_plan.hpp"

using namespace nosig;

namespace {
Config scenario(const std::string& name) {
  return load_config(std::string(NOSIG_SOURCE_DIR) + "/configs/" + name + ".json");
}

struct TempCache {
  std::filesystem::path dir;
  std::optional<std::string> old;
  TempCache() {
    if (const char* env = std::getenv("NOSIG_CACHE_DIR")) old = env;
    std::string pattern = (std::filesystem::temp_directory_path() / "nosig-p2-XXXXXX").string();
    const char* created = ::mkdtemp(pattern.data());
    if (!created) throw std::runtime_error("cannot create test cache directory");
    dir = created;
    ::setenv("NOSIG_CACHE_DIR", dir.c_str(), 1);
  }
  ~TempCache() {
    if (old) ::setenv("NOSIG_CACHE_DIR", old->c_str(), 1);
    else ::unsetenv("NOSIG_CACHE_DIR");
    std::error_code ec;
    std::filesystem::remove_all(dir, ec);
  }
};

void same_plan(const ContactPlan& a, const ContactPlan& b) {
  REQUIRE(a.num_satellites() == b.num_satellites());
  REQUIRE(a.num_stations() == b.num_stations());
  REQUIRE(a.num_steps() == b.num_steps());
  CHECK(a.step_ns() == b.step_ns());
  CHECK(a.sim_time_ns() == b.sim_time_ns());
  CHECK(a.lookahead_ns() == b.lookahead_ns());
  for (int station = 0; station < a.num_stations(); ++station) {
    const auto& x = a.stations()[station];
    const auto& y = b.stations()[station];
    CHECK(x.region == y.region);
    CHECK(x.index_in_region == y.index_in_region);
    CHECK(x.lat_deg == y.lat_deg);
    CHECK(x.lon_deg == y.lon_deg);
    CHECK(x.ecef.x == y.ecef.x);
    CHECK(x.ecef.y == y.ecef.y);
    CHECK(x.ecef.z == y.ecef.z);
    for (int other = 0; other < a.num_stations(); ++other) {
      CHECK(a.station_distance_m(station, other) == b.station_distance_m(station, other));
    }
  }
  for (int sat = 0; sat < a.num_satellites(); ++sat) {
    for (int step = 0; step < a.num_steps(); ++step) {
      const auto x = a.visible(sat, step), y = b.visible(sat, step);
      REQUIRE(x.size() == y.size());
      for (std::size_t i = 0; i < x.size(); ++i) {
        CHECK(x[i].station == y[i].station);
        CHECK(x[i].eta == y[i].eta);
        CHECK(x[i].slant_m == y[i].slant_m);
      }
    }
    for (int station = 0; station < a.num_stations(); ++station) {
      const auto x = a.intervals(sat, station), y = b.intervals(sat, station);
      REQUIRE(x.size() == y.size());
      for (std::size_t i = 0; i < x.size(); ++i) {
        CHECK(x[i].begin_ns == y[i].begin_ns);
        CHECK(x[i].end_ns == y[i].end_ns);
      }
    }
  }
}

std::string read_bytes(const std::filesystem::path& path) {
  std::ifstream in(path, std::ios::binary);
  return {std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>()};
}
void write_bytes(const std::filesystem::path& path, const std::string& bytes) {
  std::ofstream out(path, std::ios::binary | std::ios::trunc);
  out.write(bytes.data(), static_cast<std::streamsize>(bytes.size()));
}
}  // namespace

TEST_CASE("contacts: samples agree with geometry, are sorted and cover the whole plan") {
  Config c = scenario("S_direct");
  c.sim_time_s = 10.25;  // Partial last step must be clipped in interval statistics.
  c.contact.step_s = 0.3;
  const auto plan = ContactPlan::build(c, 1);
  REQUIRE(plan.num_steps() == 35);
  CHECK(plan.step_ns() == 300'000'000);
  const Constellation constellation(c, 1);
  std::size_t visible_count = 0;
  for (int sat = 0; sat < plan.num_satellites(); ++sat) {
    std::vector<int> covered(plan.num_steps() * plan.num_stations(), 0);
    for (int station = 0; station < plan.num_stations(); ++station) {
      sim_time_t previous_end = -1;
      for (const auto& interval : plan.intervals(sat, station)) {
        CHECK(interval.begin_ns > previous_end);
        CHECK(interval.end_ns > interval.begin_ns);
        CHECK(interval.end_ns <= plan.sim_time_ns());
        CHECK(interval.begin_ns % plan.step_ns() == 0);
        previous_end = interval.end_ns;
        for (int step = static_cast<int>(interval.begin_ns / plan.step_ns());
             step < plan.num_steps() && step * plan.step_ns() < interval.end_ns; ++step) {
          ++covered[step * plan.num_stations() + station];
        }
      }
    }
    for (int step = 0; step < plan.num_steps(); ++step) {
      const auto row = plan.visible(sat, step);
      int previous = -1;
      std::size_t row_index = 0;
      const auto position = constellation.ecef(sat, (step * plan.step_ns()) / 1e9);
      for (int station = 0; station < plan.num_stations(); ++station) {
        const auto angle = look(plan.stations()[station].ecef, position);
        const bool expected = angle.elevation_rad >= c.contact.min_elev_deg * std::acos(-1) / 180;
        CHECK(covered[step * plan.num_stations() + station] == (expected ? 1 : 0));
        if (!expected) continue;
        REQUIRE(row_index < row.size());
        const auto& v = row[row_index++];
        CHECK(v.station == static_cast<std::uint32_t>(station));
        CHECK(static_cast<int>(v.station) > previous);
        CHECK(v.slant_m == angle.slant_m);
        CHECK(v.eta == downlink_eta(c.channel, angle));
        CHECK(v.eta > 0);
        CHECK(v.eta <= 1);
        previous = static_cast<int>(v.station);
        ++visible_count;
      }
      CHECK(row_index == row.size());
    }
  }
  CHECK(visible_count > 0);
  CHECK_THROWS_AS(plan.visible(-1, 0), std::out_of_range);
  CHECK_THROWS_AS(plan.visible(0, plan.num_steps()), std::out_of_range);
  CHECK_THROWS_AS(plan.intervals(0, plan.num_stations()), std::out_of_range);
  CHECK_THROWS_AS(plan.station_distance_m(-1, 0), std::out_of_range);
}

TEST_CASE("contacts: S has complete passes lasting between one and twelve minutes") {
  Config c = scenario("S_direct");
  c.sim_time_s = 1500;
  const auto plan = ContactPlan::build(c, 1);
  sim_time_t longest = 0;
  int complete = 0;
  for (int sat = 0; sat < plan.num_satellites(); ++sat) {
    for (int station = 0; station < plan.num_stations(); ++station) {
      for (const auto& interval : plan.intervals(sat, station)) {
        longest = std::max(longest, interval.end_ns - interval.begin_ns);
        if (interval.begin_ns > 0 && interval.end_ns < plan.sim_time_ns()) ++complete;
      }
    }
  }
  CHECK(complete > 0);
  CHECK(longest > 60 * kNsPerSec);
  CHECK(longest < 12 * 60 * kNsPerSec);
}

TEST_CASE("contacts: S and M propagation delays respect the mode-specific lookahead") {
  for (const auto* name : {"S_direct", "M_direct", "S_memory", "M_memory"}) {
    const auto c = scenario(name);
    const auto plan = ContactPlan::build(c, 1);
    const double photon_s = 550'000 / kSpeedOfLight;
    const double fiber_s = 200'000 * c.channel.n_fiber / kSpeedOfLight;
    const double expected_s = c.mode == Mode::Direct ? photon_s : std::min(photon_s, fiber_s);
    CHECK(plan.lookahead_ns() == static_cast<sim_time_t>(std::floor(expected_s * 1e9)));
    for (int sat = 0; sat < plan.num_satellites(); ++sat) {
      for (int step = 0; step < plan.num_steps(); ++step) {
        for (const auto& v : plan.visible(sat, step)) {
          CHECK(ContactPlan::photon_delay_ns(v.slant_m) >= plan.lookahead_ns());
          CHECK(ContactPlan::photon_delay_ns(v.slant_m) == seconds_to_ns(v.slant_m / kSpeedOfLight));
        }
      }
    }
    for (int a = 0; a < plan.num_stations(); ++a) {
      CHECK(plan.station_distance_m(a, a) == 0);
      CHECK(plan.fiber_delay_ns(a, a) == 0);
      for (int b = 0; b < a; ++b) {
        const auto delay = plan.fiber_delay_ns(a, b);
        CHECK(delay == plan.fiber_delay_ns(b, a));
        CHECK(delay == seconds_to_ns(great_circle_m(plan.stations()[a], plan.stations()[b]) *
                                     c.channel.n_fiber / kSpeedOfLight));
        if (c.mode == Mode::Memory) CHECK(delay >= plan.lookahead_ns());
      }
    }
    // Memory with longer minimum station separations is limited by photon flight time.
    if (c.mode == Mode::Memory) {
      Config farther = c;
      farther.ground.min_gs_km = 500;
      CHECK(ContactPlan::build(farther, 1).lookahead_ns() ==
            static_cast<sim_time_t>(std::floor(photon_s * 1e9)));
    }
  }
  CHECK(ContactPlan::photon_delay_ns(kSpeedOfLight * 1.5e-9) == 2);
  CHECK_THROWS_AS(ContactPlan::photon_delay_ns(-1), std::invalid_argument);
  CHECK_THROWS_AS(ContactPlan::photon_delay_ns(std::numeric_limits<double>::infinity()),
                  std::invalid_argument);
  Config tiny = scenario("S_memory");
  tiny.ground.min_gs_km = 1e-12;
  CHECK_THROWS_AS(ContactPlan::build(tiny, 1), ConfigError);
}

TEST_CASE("contacts: intervals split repeated passes and exactly cover their samples") {
  Config c = scenario("S_direct");
  c.constellation = {1, 1, 0, 550, 0};
  c.ground.regions = {{"equatorial", 0, 0, 100, 2}};
  c.ground.min_gs_km = 10;
  c.sim_time_s = 20'000;
  const auto plan = ContactPlan::build(c, 3);
  for (int station = 0; station < plan.num_stations(); ++station) {
    const auto intervals = plan.intervals(0, station);
    CHECK(intervals.size() >= 3);
    std::vector<int> covered(plan.num_steps(), 0);
    sim_time_t previous_end = -1;
    for (const auto& interval : intervals) {
      CHECK(interval.begin_ns > previous_end);
      previous_end = interval.end_ns;
      for (int step = static_cast<int>(interval.begin_ns / plan.step_ns());
           step < plan.num_steps() && step * plan.step_ns() < interval.end_ns; ++step) {
        ++covered[step];
      }
    }
    for (int step = 0; step < plan.num_steps(); ++step) {
      const auto row = plan.visible(0, step);
      const bool visible = std::any_of(row.begin(), row.end(), [&](const auto& v) {
        return v.station == static_cast<std::uint32_t>(station);
      });
      CHECK(covered[step] == (visible ? 1 : 0));
    }
  }
}

TEST_CASE("contacts: cache key sees exactly geometry config and seed") {
  const Config c = scenario("S_direct");
  const auto key = ContactPlan::cache_key(c, 1);
  CHECK(key.size() == 16);
  Config other = c;
  other.name = "other";
  other.mode = Mode::Memory;
  other.source.rate_hz *= 2;
  other.station.memories *= 2;
  other.engine.chunk = 8;
  other.engine.sticky_slack = .2;
  other.trace.bin_ms *= 2;
  CHECK(ContactPlan::cache_key(other, 1) == key);
  CHECK(ContactPlan::cache_key(c, 2) != key);
  for (int field = 0; field < 6; ++field) {
    other = c;
    if (field == 0) other.constellation.altitude_km += 1;
    if (field == 1) other.ground.regions[0].lat_deg += 1;
    if (field == 2) other.contact.step_s *= 2;
    if (field == 3) other.channel.extra_loss_db += 1;
    if (field == 4) other.sim_time_s += 1;
    if (field == 5) other.channel.n_fiber += 0.01;
    CHECK(ContactPlan::cache_key(other, 1) != key);
  }
}

TEST_CASE("contacts: fresh and cached plans match exactly; corrupt and mismatched caches rebuild") {
  TempCache cache;
  const Config c = scenario("S_direct");
  const auto fresh = ContactPlan::build(c, 1);
  const auto first = ContactPlan::make(c, 1);
  CHECK_FALSE(first.loaded_from_cache());
  const auto path = ContactPlan::cache_path(c, 1);
  REQUIRE(std::filesystem::exists(path));
  CHECK(path.parent_path() == cache.dir);
  const auto cached = ContactPlan::make(c, 1);
  CHECK(cached.loaded_from_cache());
  same_plan(fresh, first);
  same_plan(fresh, cached);
  same_plan(fresh, ContactPlan::build(c, 1));

  const auto good = read_bytes(path);
  REQUIRE(good.size() > 100);
  auto broken = good;
  broken[broken.size() / 2] ^= 1;
  write_bytes(path, broken);
  const auto repaired = ContactPlan::make(c, 1);
  CHECK_FALSE(repaired.loaded_from_cache());
  same_plan(fresh, repaired);
  CHECK(read_bytes(path) == good);
  write_bytes(path, good.substr(0, good.size() - 1));
  CHECK_FALSE(ContactPlan::make(c, 1).loaded_from_cache());
  // Valid cache for a different seed, placed under this key, must also be ignored.
  ContactPlan::make(c, 2);
  std::filesystem::copy_file(ContactPlan::cache_path(c, 2), path,
                             std::filesystem::copy_options::overwrite_existing);
  const auto mismatch = ContactPlan::make(c, 1);
  CHECK_FALSE(mismatch.loaded_from_cache());
  same_plan(fresh, mismatch);
  // Direct and memory share cached samples but compute the mode-specific lookahead anew.
  Config memory = c;
  memory.mode = Mode::Memory;
  const auto shared = ContactPlan::make(memory, 1);
  CHECK(shared.loaded_from_cache());
  CHECK(shared.lookahead_ns() < cached.lookahead_ns());
  same_plan(ContactPlan::build(memory, 1), shared);
}

TEST_CASE("contacts: simultaneous cache writers produce identical samples and a valid cache") {
  TempCache cache;
  const Config c = scenario("M_direct");
  std::optional<ContactPlan> a, b;
  std::exception_ptr error_a, error_b;
  std::thread first([&] {
    try { a = ContactPlan::make(c, 42); } catch (...) { error_a = std::current_exception(); }
  });
  std::thread second([&] {
    try { b = ContactPlan::make(c, 42); } catch (...) { error_b = std::current_exception(); }
  });
  first.join();
  second.join();
  REQUIRE_FALSE(error_a);
  REQUIRE_FALSE(error_b);
  REQUIRE(a.has_value());
  REQUIRE(b.has_value());
  same_plan(*a, *b);
  const auto cached = ContactPlan::make(c, 42);
  CHECK(cached.loaded_from_cache());
  same_plan(*a, cached);
  for (const auto& entry : std::filesystem::directory_iterator(cache.dir)) {
    CHECK(entry.path().extension() == ".bin");  // No abandoned temporary files.
  }
}

TEST_CASE("contacts: an unavailable cache is harmless") {
  TempCache cache;
  const auto file = cache.dir / "file";
  write_bytes(file, "not a directory");
  ::setenv("NOSIG_CACHE_DIR", file.c_str(), 1);
  const auto c = scenario("S_direct");
  const auto plan = ContactPlan::make(c, 1);
  CHECK_FALSE(plan.loaded_from_cache());
  same_plan(ContactPlan::build(c, 1), plan);
}

TEST_CASE("contacts: empty plans and steps longer than the simulation are supported") {
  TempCache cache;
  Config c = scenario("S_direct");
  c.constellation = {1, 1, 0, 550, 0};
  c.ground.regions = {{"polar", 90, 180, 100, 2}};
  c.ground.min_gs_km = 10;
  c.sim_time_s = 0.25;
  const auto plan = ContactPlan::make(c, 1);
  CHECK(plan.num_steps() == 1);
  CHECK(plan.visible(0, 0).empty());
  CHECK(plan.intervals(0, 0).empty());
  CHECK(plan.intervals(0, 1).empty());
  const auto cached = ContactPlan::make(c, 1);
  CHECK(cached.loaded_from_cache());
  same_plan(plan, cached);
}

TEST_CASE("contacts: cache format and index validation also reject checksummed malformed files") {
  TempCache cache;
  const auto c = scenario("S_direct");
  const auto fresh = ContactPlan::make(c, 1);
  const auto path = ContactPlan::cache_path(c, 1);
  const auto good = read_bytes(path);
  std::uint32_t identity_size = 0;
  for (int i = 0; i < 4; ++i) {
    identity_size |= static_cast<std::uint32_t>(static_cast<unsigned char>(good[8 + i])) << (i * 8);
  }
  const auto offsets_start = 12 + identity_size + 8;
  const auto visible_start = offsets_start +
      (static_cast<std::size_t>(fresh.num_satellites()) * fresh.num_steps() + 1) * 8;
  for (int kind = 0; kind < 4; ++kind) {
    auto bytes = good.substr(0, good.size() - 8);
    if (kind == 0) bytes[0] = 'X';
    if (kind == 1) bytes[offsets_start] = 1;  // offsets[0] must be zero.
    if (kind == 2) {
      for (int i = 0; i < 4; ++i) bytes[visible_start + i] = '\xff';  // Bad station.
    }
    if (kind == 3) {
      // IEEE quiet NaN in eta. The checksum alone does not make a file trustworthy.
      const std::uint64_t nan_bits = 0x7ff8000000000000ull;
      for (int i = 0; i < 8; ++i) bytes[visible_start + 4 + i] = static_cast<char>(nan_bits >> (i * 8));
    }
    const auto checksum = fnv1a64(bytes);
    for (int i = 0; i < 8; ++i) bytes.push_back(static_cast<char>(checksum >> (i * 8)));
    write_bytes(path, bytes);
    const auto rebuilt = ContactPlan::make(c, 1);
    CHECK_FALSE(rebuilt.loaded_from_cache());
    same_plan(fresh, rebuilt);
  }
}
