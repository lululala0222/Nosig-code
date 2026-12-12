// Scenario configuration: JSON file -> typed struct with defaults and validation.
//
// Every physics parameter of the model comes from here (AGENTS.md: no magic numbers in model
// code). Unknown keys are errors, so a typo in a config file cannot silently fall back to a
// default. Config hash = FNV-1a (64 bit) of the canonical JSON dump of the full struct, i.e.
// after defaults and the --sim-time override are applied; it does not depend on formatting,
// key order, or which defaults the file spells out.
#pragma once

#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

namespace nosig {

struct ConfigError : std::runtime_error {
  using std::runtime_error::runtime_error;
};

enum class Mode { Direct, Memory };

// Walker-delta constellation T/P/F with T = planes * sats_per_plane, circular orbits.
struct ExplicitOrbitConfig {
  double raan_deg = 0, phase_deg = 0, start_epoch_s = 0;
};
struct StaticEcefConfig { double lat_deg = 0, lon_deg = 0; };
struct ConstellationConfig {
  int planes = 12;
  int sats_per_plane = 12;
  int phasing = 1;               // Walker phasing factor F
  double altitude_km = 550.0;
  double inclination_deg = 53.0;
  std::optional<ExplicitOrbitConfig> explicit_orbit;
  std::optional<StaticEcefConfig> static_ecef;
};

struct RegionConfig {
  std::string name;
  double lat_deg = 0.0;
  double lon_deg = 0.0;
  double radius_km = 1500.0;
  int count = 5;                 // ground stations drawn in this region
};

struct ExplicitStationConfig { double lat_deg = 0, lon_deg = 0; int region = 0; };
struct GroundConfig {
  std::vector<RegionConfig> regions;  // default: the four regions of the paper
  std::optional<std::vector<ExplicitStationConfig>> stations;
  double min_gs_km = 200.0;           // minimum great-circle distance between two stations
};

struct ContactConfig {
  double step_s = 1.0;           // contact plan sampling period
  double min_elev_deg = 20.0;    // visibility threshold
};

// eta = eta_diff * eta_atm * eta_det * 10^(-extra_loss_db / 10),
// eta_diff = min(1, (d_rx_m / (theta_rad * slant))^2), eta_atm = t0^(1 / sin(elevation)).
struct ChannelConfig {
  double d_rx_m = 1.0;           // receiver aperture
  double theta_rad = 10e-6;      // beam divergence, full angle
  double t0 = 0.8;               // zenith atmospheric transmittance
  double eta_det = 0.5;          // detector efficiency
  double extra_loss_db = 0.0;    // fixed extra loss per downlink (Micius calibration)
  double n_fiber = 1.47;         // refractive index of the classical fiber links
};

struct SourceConfig {
  double rate_hz = 1e9;          // pair source brightness R
  double f0 = 0.98;              // Werner fidelity of an emitted pair
  int pairs_per_sat = 2;         // K chains: direct disjoint pairs; memory one hub and distinct leaves
};

struct StationConfig {
  double e_det = 0.01;           // detector flip probability (direct mode measurement)
  double t2_s = 1.0;             // memory depolarizing time constant; <= 0 means no decoherence
  int memories = 16;             // M memory slots per station
  double cutoff_ms = 50.0;       // cutoff timer tau
  double p_swap = 0.5;           // BSM success probability
};

// Engine tuning knobs. They never change event counts or metrics.
struct EngineConfig {
  int resort_period = -1;        // dynamic scheduler: -1 = ceil(log2 n), 0 = every round
  double sticky_slack = 0.02;    // sticky LPT: an LP stays with its owner if the owner is within
                                 // slack * target of the lightest worker
  int chunk = 0;                 // LPs claimed per atomic fetch; 0 = automatic
  int shards = 0;                // manager threads of the sharded store; 0 = automatic
  int spin_iters = 4096;         // barrier spin iterations before sleeping on a futex
};

struct TraceConfig {
  double max_ops_time_s = 0.0; // 0 = whole run
  double bin_ms = 10.0;          // per-LP event count bin width
};

struct Config {
  std::string name;              // defaults to the file stem
  Mode mode = Mode::Direct;
  double sim_time_s = 10.0;
  ConstellationConfig constellation;
  GroundConfig ground;
  ContactConfig contact;
  ChannelConfig channel;
  SourceConfig source;
  StationConfig station;
  EngineConfig engine;
  TraceConfig trace;

  int num_satellites() const { return constellation.planes * constellation.sats_per_plane; }
  int num_stations() const;
};

const char* to_string(Mode m);

// The four ground regions of the paper (count = 5 each).
std::vector<RegionConfig> default_regions();

// Parse and validate. `default_name` is used when the JSON has no "name".
Config config_from_json(const nlohmann::json& j, const std::string& default_name = "unnamed");
Config load_config(const std::string& path);

// Range checks; throws ConfigError. load_config / config_from_json already call it; call it
// again after changing fields by hand (e.g. the --sim-time override).
void validate(const Config& c);

// Full struct as JSON (every field, sorted keys). This is the canonical form.
nlohmann::json to_json(const Config& c);

// FNV-1a 64-bit of to_json(c).dump(), as 16 lowercase hex digits.
std::string config_hash(const Config& c);

std::uint64_t fnv1a64(const std::string& bytes);

}  // namespace nosig
