#include <doctest/doctest.h>

#include <cmath>
#include <numbers>
#include <string>

#include "core/rng.hpp"
#include "model/geometry.hpp"

using namespace nosig;

namespace {
double length(Vec3 v) { return std::sqrt(v.x * v.x + v.y * v.y + v.z * v.z); }
Config scenario(const std::string& name) {
  return load_config(std::string(NOSIG_SOURCE_DIR) + "/configs/" + name + ".json");
}
}  // namespace

TEST_CASE("geometry: zenith, horizon and spherical distances") {
  const double h = 550'000;
  const Vec3 ground = ground_ecef(0, 0);
  const auto zenith = look(ground, {kEarthRadiusM + h, 0, 0});
  CHECK(zenith.elevation_rad == doctest::Approx(std::numbers::pi / 2));
  CHECK(zenith.slant_m == doctest::Approx(h));
  CHECK(look(ground, {kEarthRadiusM, h, 0}).elevation_rad == doctest::Approx(0));
  const Station a{0, 0, 0, 0, ground};
  const Station b{0, 1, 0, 90, ground_ecef(0, 90)};
  const Station antipodal{0, 2, 0, 180, ground_ecef(0, 180)};
  CHECK(great_circle_m(a, a) == 0);
  CHECK(great_circle_m(a, b) == doctest::Approx(kEarthRadiusM * std::numbers::pi / 2));
  CHECK(great_circle_m(a, antipodal) == doctest::Approx(kEarthRadiusM * std::numbers::pi));
  CHECK_THROWS_AS(look({0, 0, 0}, ground), std::invalid_argument);
}

TEST_CASE("geometry: ground placement is separated, in-region and reproducible for S M L") {
  for (const auto* name : {"S_direct", "M_direct", "L_direct"}) {
    const Config c = scenario(name);
    const auto stations = place_stations(c, 1), again = place_stations(c, 1);
    const auto different = place_stations(c, 2);
    REQUIRE(stations.size() == static_cast<std::size_t>(c.num_stations()));
    CHECK(stations[0].lat_deg != different[0].lat_deg);
    int at = 0;
    for (std::size_t ri = 0; ri < c.ground.regions.size(); ++ri) {
      const auto& reg = c.ground.regions[ri];
      Station center{0, 0, reg.lat_deg, reg.lon_deg, ground_ecef(reg.lat_deg, reg.lon_deg)};
      for (int i = 0; i < reg.count; ++i, ++at) {
        const auto& s = stations[at];
        CHECK(s.region == static_cast<int>(ri));
        CHECK(s.index_in_region == i);
        CHECK(s.lat_deg == again[at].lat_deg);
        CHECK(s.lon_deg == again[at].lon_deg);
        CHECK(s.ecef.x == again[at].ecef.x);
        CHECK(length(s.ecef) == doctest::Approx(kEarthRadiusM));
        CHECK(great_circle_m(s, center) <= reg.radius_km * 1000 + 1e-7);
        for (int j = 0; j < at; ++j) {
          CHECK(great_circle_m(s, stations[j]) >= c.ground.min_gs_km * 1000);
        }
      }
    }
  }
}

TEST_CASE("geometry: impossible placement fails instead of looping forever") {
  Config c = scenario("S_direct");
  c.ground.regions = {{"tiny", 90, 179, 0.001, 2}};
  CHECK_THROWS_AS(place_stations(c, 1), ConfigError);
  c.ground.regions = {{"oversized", 0, 0, 30'000, 2}};
  CHECK_THROWS_AS(place_stations(c, 1), ConfigError);
}

TEST_CASE("geometry: spherical cap sampling works across poles and the date line") {
  Config c = scenario("S_direct");
  c.ground.regions = {{"north", 90, 180, 1000, 5}, {"south", -89, -179, 1000, 5}};
  const auto stations = place_stations(c, 5);
  REQUIRE(stations.size() == 10);
  for (const auto& station : stations) {
    const auto& region = c.ground.regions[station.region];
    const Station center{0, 0, region.lat_deg, region.lon_deg,
                          ground_ecef(region.lat_deg, region.lon_deg)};
    CHECK(station.lat_deg >= -90);
    CHECK(station.lat_deg <= 90);
    CHECK(station.lon_deg >= -180);
    CHECK(station.lon_deg <= 180);
    CHECK(great_circle_m(station, center) <= region.radius_km * 1000);
  }
}

TEST_CASE("geometry: Walker RAAN, plane phase, circular radius and Earth rotation") {
  const Config c = scenario("S_direct");
  const Constellation constellation(c, 7), again(c, 7), different(c, 8);
  CHECK(constellation.size() == 144);
  CHECK(constellation.start_epoch_s() == again.start_epoch_s());
  CHECK(constellation.start_epoch_s() != different.start_epoch_s());
  Rng epoch_rng(7, rng_stream::kStartEpoch);
  CHECK(constellation.start_epoch_s() == epoch_rng.uniform() *
        (2 * std::numbers::pi / kEarthRotationRadS));
  const double epoch = constellation.start_epoch_s();
  const double radius = kEarthRadiusM + 550'000;
  const Vec3 zero = constellation.ecef(0, -epoch);
  CHECK(zero.x == doctest::Approx(radius));
  CHECK(std::abs(zero.y) < 1e-7);
  CHECK(std::abs(zero.z) < 1e-7);
  // Slot 0 in plane 1 has RAAN=2pi/P and argument of latitude=2pi*F/T.
  const double raan = 2 * std::numbers::pi / 12, phase = 2 * std::numbers::pi / 144;
  const double inc = 53 * std::numbers::pi / 180;
  const Vec3 adjacent = constellation.ecef(12, -epoch);
  CHECK(adjacent.x == doctest::Approx(radius * (std::cos(raan) * std::cos(phase) -
                                              std::sin(raan) * std::sin(phase) * std::cos(inc))));
  CHECK(adjacent.y == doctest::Approx(radius * (std::sin(raan) * std::cos(phase) +
                                              std::cos(raan) * std::sin(phase) * std::cos(inc))));
  CHECK(adjacent.z == doctest::Approx(radius * std::sin(phase) * std::sin(inc)));
  CHECK(constellation.period_s() > 5000);
  CHECK(constellation.period_s() < 6000);
  // After a full orbit ECI returns to its start, but ECEF has rotated west.
  const double period = constellation.period_s();
  const Vec3 full = constellation.ecef(0, period - epoch);
  CHECK(full.x == doctest::Approx(radius * std::cos(kEarthRotationRadS * period)));
  CHECK(full.y == doctest::Approx(-radius * std::sin(kEarthRotationRadS * period)));
  CHECK(std::abs(full.z) < 1e-6);
  for (int sat = 0; sat < constellation.size(); ++sat) {
    CHECK(length(constellation.ecef(sat, 123.5)) == doctest::Approx(radius));
  }
  CHECK_THROWS_AS(constellation.ecef(-1, 0), std::out_of_range);
}

TEST_CASE("geometry: transmissivity agrees with hand-computed values") {
  ChannelConfig c;
  CHECK(downlink_eta(c, {std::numbers::pi / 2, 1e6}) == doctest::Approx(0.004));
  CHECK(downlink_eta(c, {std::numbers::pi / 6, 1e6}) == doctest::Approx(0.0032));
  CHECK(downlink_eta(c, {std::numbers::pi / 2, 1000}) == doctest::Approx(0.4));
  CHECK(downlink_eta(c, {0, 1e6}) == 0);
  c.extra_loss_db = 10;
  CHECK(downlink_eta(c, {std::numbers::pi / 2, 1e6}) == doctest::Approx(0.0004));
}
