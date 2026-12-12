#include "model/geometry.hpp"

#include <algorithm>
#include <cmath>
#include <numbers>
#include <stdexcept>

#include "core/rng.hpp"

namespace nosig {
namespace {
constexpr double kPi = std::numbers::pi;
constexpr double kRad = kPi / 180.0;
double norm(Vec3 v) { return std::sqrt(v.x * v.x + v.y * v.y + v.z * v.z); }
}  // namespace

Vec3 ground_ecef(double lat_deg, double lon_deg) {
  const double lat = lat_deg * kRad, lon = lon_deg * kRad;
  const double r_xy = kEarthRadiusM * std::cos(lat);
  return {r_xy * std::cos(lon), r_xy * std::sin(lon), kEarthRadiusM * std::sin(lat)};
}

double great_circle_m(const Station& a, const Station& b) {
  // atan2 of cross/dot remains accurate for both nearby and antipodal stations.
  const Vec3 x = a.ecef, y = b.ecef;
  const Vec3 cross{x.y * y.z - x.z * y.y, x.z * y.x - x.x * y.z,
                   x.x * y.y - x.y * y.x};
  return kEarthRadiusM * std::atan2(norm(cross), x.x * y.x + x.y * y.y + x.z * y.z);
}

std::vector<Station> place_stations(const Config& c, std::uint64_t seed) {
  validate(c);
  Rng rng(seed, rng_stream::kGroundPlacement);
  std::vector<Station> stations;
  stations.reserve(c.num_stations());
  if (c.ground.stations) {
    std::vector<int> indices(c.ground.regions.size(), 0);
    for (const auto& x : *c.ground.stations) {
      Station s{x.region, indices[x.region]++, x.lat_deg, x.lon_deg, ground_ecef(x.lat_deg, x.lon_deg)};
      for (const auto& prev : stations)
        if (great_circle_m(s, prev) < c.ground.min_gs_km * 1000)
          throw ConfigError("explicit stations violate ground.min_gs_km");
      stations.push_back(s);
    }
    return stations;
  }
  for (std::size_t ri = 0; ri < c.ground.regions.size(); ++ri) {
    const auto& reg = c.ground.regions[ri];
    if (reg.radius_km * 1000 > kPi * kEarthRadiusM) {
      throw ConfigError("region radius exceeds half the Earth's circumference");
    }
    const double lat = reg.lat_deg * kRad, lon = reg.lon_deg * kRad;
    const Vec3 center{std::cos(lat) * std::cos(lon), std::cos(lat) * std::sin(lon),
                      std::sin(lat)};
    const Vec3 east{-std::sin(lon), std::cos(lon), 0};
    const Vec3 north{-std::sin(lat) * std::cos(lon), -std::sin(lat) * std::sin(lon),
                     std::cos(lat)};
    const double cap_half_sin = std::sin(reg.radius_km * 1000 / (2 * kEarthRadiusM));
    for (int index = 0; index < reg.count; ++index) {
      bool placed = false;
      // Setup-only rejection sampling. A bound prevents hangs for impossible packings.
      constexpr int kMaxAttemptsPerStation = 100'000;
      for (int attempt = 0; attempt < kMaxAttemptsPerStation; ++attempt) {
        const double d = 2 * std::asin(cap_half_sin * std::sqrt(rng.uniform()));
        const double bearing = 2 * kPi * rng.uniform();
        const double a = std::cos(d), b = std::sin(d) * std::cos(bearing),
                     e = std::sin(d) * std::sin(bearing);
        const Vec3 v{a * center.x + b * north.x + e * east.x,
                     a * center.y + b * north.y + e * east.y,
                     a * center.z + b * north.z + e * east.z};
        const double lat_deg = std::atan2(v.z, std::hypot(v.x, v.y)) / kRad;
        const double lon_deg = std::atan2(v.y, v.x) / kRad;
        Station s{static_cast<int>(ri), index, lat_deg, lon_deg, ground_ecef(lat_deg, lon_deg)};
        const bool separated = std::all_of(stations.begin(), stations.end(), [&](const auto& prev) {
          return great_circle_m(s, prev) >= c.ground.min_gs_km * 1000;
        });
        if (separated) {
          stations.push_back(s);
          placed = true;
          break;
        }
      }
      if (!placed) throw ConfigError("cannot place station " + std::to_string(index) +
                                     " in region " + reg.name + " with ground.min_gs_km");
    }
  }
  return stations;
}

Constellation::Constellation(const Config& c, std::uint64_t seed) {
  validate(c);
  const auto& k = c.constellation;
  planes_ = k.planes;
  slots_ = k.sats_per_plane;
  phasing_ = k.phasing;
  radius_ = kEarthRadiusM + k.altitude_km * 1000;
  sin_i_ = std::sin(k.inclination_deg * kRad);
  cos_i_ = std::cos(k.inclination_deg * kRad);
  motion_ = std::sqrt(kEarthGm / (radius_ * radius_ * radius_));
  Rng rng(seed, rng_stream::kStartEpoch);
  if (k.explicit_orbit) {
    epoch_s_ = k.explicit_orbit->start_epoch_s;
    raan_offset_ = k.explicit_orbit->raan_deg * kRad;
    phase_offset_ = k.explicit_orbit->phase_deg * kRad;
  } else epoch_s_ = rng.uniform() * (2 * kPi / kEarthRotationRadS);
  if (k.static_ecef) {
    const auto v = ground_ecef(k.static_ecef->lat_deg, k.static_ecef->lon_deg);
    const double scale = radius_ / kEarthRadiusM;
    static_position_ = Vec3{v.x*scale, v.y*scale, v.z*scale};
  }
}

Vec3 Constellation::ecef(int sat, double t_s) const {
  if (sat < 0 || sat >= size()) throw std::out_of_range("satellite index");
  if (static_position_) return *static_position_;
  const int plane = sat / slots_, slot = sat % slots_;
  const double elapsed = epoch_s_ + t_s;
  const double u = phase_offset_ + 2 * kPi * slot / slots_ + 2 * kPi * phasing_ * plane / size() +
                   motion_ * elapsed;
  // Rz(-omega*t) Rz(RAAN) Rx(i) (r*cos(u), r*sin(u), 0).
  const double raan = raan_offset_ + 2 * kPi * plane / planes_ - kEarthRotationRadS * elapsed;
  const double cu = std::cos(u), su = std::sin(u), co = std::cos(raan), so = std::sin(raan);
  return {radius_ * (co * cu - so * su * cos_i_),
          radius_ * (so * cu + co * su * cos_i_), radius_ * su * sin_i_};
}

double Constellation::period_s() const { return 2 * kPi / motion_; }

LookAngle look(const Vec3& station, const Vec3& sat) {
  const Vec3 d{sat.x - station.x, sat.y - station.y, sat.z - station.z};
  const double slant = norm(d), radius = norm(station);
  if (!(slant > 0 && radius > 0)) throw std::invalid_argument("degenerate look geometry");
  const double sine = (d.x * station.x + d.y * station.y + d.z * station.z) / (slant * radius);
  return {std::asin(std::clamp(sine, -1.0, 1.0)), slant};
}

double downlink_eta(const ChannelConfig& c, const LookAngle& angle) {
  if (angle.elevation_rad <= 0) return 0;
  const double aperture_ratio = c.d_rx_m / (c.theta_rad * angle.slant_m);
  const double eta_diff = std::min(1.0, aperture_ratio * aperture_ratio);
  return eta_diff * std::pow(c.t0, 1 / std::sin(angle.elevation_rad)) * c.eta_det *
         std::pow(10.0, -c.extra_loss_db / 10);
}

}  // namespace nosig
