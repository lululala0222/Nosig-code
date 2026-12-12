// Spherical Earth, circular two-body Walker-delta orbits. All quantities are SI.
#pragma once

#include <cstdint>
#include <vector>

#include "core/config.hpp"

namespace nosig {

// NASA Earth Fact Sheet, volumetric mean radius (spherical approximation):
// https://nssdc.gsfc.nasa.gov/planetary/factsheet/earthfact.html
inline constexpr double kEarthRadiusM = 6'371'000.0;
// IERS Numerical Standards (TN13): geocentric GM and nominal mean angular velocity.
// https://www.iers.org/fileadmin/SharedDocs/Publikationen/EN/IERS/Publications/tn/TechnNote13/tn13_NUMERICAL_STANDARDS.pdf
inline constexpr double kEarthGm = 3.986004418e14;       // m^3 / s^2
inline constexpr double kEarthRotationRadS = 7.292115e-5;

struct Vec3 { double x, y, z; };  // meters

struct Station {
  int region;
  int index_in_region;
  double lat_deg, lon_deg;
  Vec3 ecef;
};

Vec3 ground_ecef(double lat_deg, double lon_deg);
// Uniform area draws in each spherical cap, rejected against ALL earlier stations.
// Concatenated in region/draw order. Throws ConfigError if placement cannot be completed.
std::vector<Station> place_stations(const Config&, std::uint64_t seed);
double great_circle_m(const Station& a, const Station& b);

class Constellation {
 public:
  Constellation(const Config&, std::uint64_t seed);
  // sat = plane * sats_per_plane + slot; t_s is relative to simulation start.
  Vec3 ecef(int sat, double t_s) const;
  int size() const { return planes_ * slots_; }
  double period_s() const;
  // Uniform in one nominal sidereal day; epoch zero has ECI and ECEF axes aligned.
  double start_epoch_s() const { return epoch_s_; }

 private:
  int planes_, slots_, phasing_;
  double raan_offset_ = 0, phase_offset_ = 0;
  std::optional<Vec3> static_position_;
  double radius_, sin_i_, cos_i_, motion_, epoch_s_;
};

struct LookAngle { double elevation_rad; double slant_m; };
LookAngle look(const Vec3& station_ecef, const Vec3& sat_ecef);

// A downlink's piecewise-constant transmissivity, including extra_loss_db.
// Returns zero below the horizon. Config has already been validated by the caller.
double downlink_eta(const ChannelConfig&, const LookAngle&);

}  // namespace nosig
