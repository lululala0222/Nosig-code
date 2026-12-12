#include "core/config.hpp"

#include <cmath>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <set>
#include <sstream>

#include "core/types.hpp"

namespace nosig {

using nlohmann::json;

namespace {

// Reads the members of one JSON object and rejects the ones nobody asked for.
class ObjReader {
 public:
  ObjReader(const json& j, std::string path) : j_(j), path_(std::move(path)) {
    if (!j_.is_object()) throw ConfigError(path_ + ": expected a JSON object");
  }

  void get(const char* key, double& out) {
    if (const json* v = find(key)) {
      if (!v->is_number()) fail(key, "expected a number");
      out = v->get<double>();
    }
  }
  void get(const char* key, int& out) {
    if (const json* v = find(key)) {
      if (!v->is_number_integer()) fail(key, "expected an integer");
      out = v->get<int>();
    }
  }
  void get(const char* key, std::string& out) {
    if (const json* v = find(key)) {
      if (!v->is_string()) fail(key, "expected a string");
      out = v->get<std::string>();
    }
  }
  // Returns the member or nullptr; marks it as consumed.
  const json* find(const char* key) {
    seen_.insert(key);
    auto it = j_.find(key);
    return it == j_.end() ? nullptr : &*it;
  }
  std::string child_path(const char* key) const { return path_ + "." + key; }

  void finish() const {
    for (auto it = j_.begin(); it != j_.end(); ++it) {
      if (!seen_.count(it.key())) throw ConfigError(path_ + ": unknown key \"" + it.key() + "\"");
    }
  }

 private:
  [[noreturn]] void fail(const char* key, const char* what) const {
    throw ConfigError(path_ + "." + key + ": " + what);
  }
  const json& j_;
  std::string path_;
  std::set<std::string> seen_;
};

void require(bool ok, const std::string& what) {
  if (!ok) throw ConfigError("config: " + what);
}

bool finite(double x) { return std::isfinite(x); }

}  // namespace

const char* to_string(Mode m) { return m == Mode::Direct ? "direct" : "memory"; }

std::vector<RegionConfig> default_regions() {
  return {
      {"Europe", 50.0, 10.0, 1500.0, 5},
      {"East Asia", 33.0, 120.0, 1500.0, 5},
      {"North America", 40.0, -95.0, 1500.0, 5},
      {"South America", -23.0, -47.0, 1500.0, 5},
  };
}

int Config::num_stations() const {
  if (ground.stations) return static_cast<int>(ground.stations->size());
  int n = 0;
  for (const auto& r : ground.regions) n += r.count;
  return n;
}

Config config_from_json(const json& j, const std::string& default_name) {
  Config c;
  c.name = default_name;
  c.ground.regions = default_regions();

  ObjReader top(j, "config");
  top.get("name", c.name);
  std::string mode = to_string(c.mode);
  top.get("mode", mode);
  if (mode == "direct") {
    c.mode = Mode::Direct;
  } else if (mode == "memory") {
    c.mode = Mode::Memory;
  } else {
    throw ConfigError("config.mode: expected \"direct\" or \"memory\", got \"" + mode + "\"");
  }
  top.get("sim_time_s", c.sim_time_s);

  if (const json* v = top.find("constellation")) {
    ObjReader r(*v, top.child_path("constellation"));
    r.get("planes", c.constellation.planes);
    r.get("sats_per_plane", c.constellation.sats_per_plane);
    r.get("phasing", c.constellation.phasing);
    r.get("altitude_km", c.constellation.altitude_km);
    r.get("inclination_deg", c.constellation.inclination_deg);
    if (const auto* e = r.find("explicit")) {
      ObjReader er(*e, "config.constellation.explicit");
      ExplicitOrbitConfig x;
      er.get("raan_deg", x.raan_deg); er.get("phase_deg", x.phase_deg);
      er.get("start_epoch_s", x.start_epoch_s); er.finish();
      c.constellation.explicit_orbit = x;
    }
    if (const auto* e = r.find("static_ecef")) {
      ObjReader er(*e, "config.constellation.static_ecef");
      StaticEcefConfig x;
      er.get("lat_deg", x.lat_deg); er.get("lon_deg", x.lon_deg); er.finish();
      c.constellation.static_ecef = x;
    }
    r.finish();
  }
  if (const json* v = top.find("ground")) {
    ObjReader r(*v, top.child_path("ground"));
    r.get("min_gs_km", c.ground.min_gs_km);
    if (const auto* e = r.find("stations")) {
      if (!e->is_array()) throw ConfigError("config.ground.stations: expected array");
      c.ground.stations.emplace();
      for (const auto& j : *e) {
        ObjReader sr(j, "config.ground.stations[]");
        ExplicitStationConfig x;
        sr.get("lat_deg", x.lat_deg); sr.get("lon_deg", x.lon_deg);
        sr.get("region", x.region); sr.finish();
        c.ground.stations->push_back(x);
      }
    }
    if (const json* regs = r.find("regions")) {
      if (!regs->is_array()) throw ConfigError("config.ground.regions: expected an array");
      c.ground.regions.clear();
      std::size_t i = 0;
      for (const auto& e : *regs) {
        ObjReader rr(e, "config.ground.regions[" + std::to_string(i++) + "]");
        RegionConfig reg;
        rr.get("name", reg.name);
        rr.get("lat_deg", reg.lat_deg);
        rr.get("lon_deg", reg.lon_deg);
        rr.get("radius_km", reg.radius_km);
        rr.get("count", reg.count);
        rr.finish();
        c.ground.regions.push_back(std::move(reg));
      }
    }
    // Shorthand: the same number of stations in every region.
    if (const json* n = r.find("stations_per_region")) {
      if (!n->is_number_integer()) {
        throw ConfigError("config.ground.stations_per_region: expected an integer");
      }
      for (auto& reg : c.ground.regions) reg.count = n->get<int>();
    }
    r.finish();
  }
  if (const json* v = top.find("contact")) {
    ObjReader r(*v, top.child_path("contact"));
    r.get("step_s", c.contact.step_s);
    r.get("min_elev_deg", c.contact.min_elev_deg);
    r.finish();
  }
  if (const json* v = top.find("channel")) {
    ObjReader r(*v, top.child_path("channel"));
    r.get("d_rx_m", c.channel.d_rx_m);
    r.get("theta_rad", c.channel.theta_rad);
    r.get("t0", c.channel.t0);
    r.get("eta_det", c.channel.eta_det);
    r.get("extra_loss_db", c.channel.extra_loss_db);
    r.get("n_fiber", c.channel.n_fiber);
    r.finish();
  }
  if (const json* v = top.find("source")) {
    ObjReader r(*v, top.child_path("source"));
    r.get("rate_hz", c.source.rate_hz);
    r.get("f0", c.source.f0);
    r.get("pairs_per_sat", c.source.pairs_per_sat);
    r.finish();
  }
  if (const json* v = top.find("station")) {
    ObjReader r(*v, top.child_path("station"));
    r.get("e_det", c.station.e_det);
    r.get("t2_s", c.station.t2_s);
    r.get("memories", c.station.memories);
    r.get("cutoff_ms", c.station.cutoff_ms);
    r.get("p_swap", c.station.p_swap);
    r.finish();
  }
  if (const json* v = top.find("engine")) {
    ObjReader r(*v, top.child_path("engine"));
    r.get("resort_period", c.engine.resort_period);
    r.get("chunk", c.engine.chunk);
    r.get("sticky_slack", c.engine.sticky_slack);
    r.get("shards", c.engine.shards);
    r.get("spin_iters", c.engine.spin_iters);
    r.finish();
  }
  if (const json* v = top.find("trace")) {
    ObjReader r(*v, top.child_path("trace"));
    r.get("bin_ms", c.trace.bin_ms);
    r.get("max_ops_time_s", c.trace.max_ops_time_s);
    r.finish();
  }
  top.finish();

  validate(c);
  return c;
}

Config load_config(const std::string& path) {
  std::ifstream in(path);
  if (!in) throw ConfigError("cannot open config file: " + path);
  json j;
  try {
    j = json::parse(in, nullptr, /*allow_exceptions=*/true, /*ignore_comments=*/true);
  } catch (const json::exception& e) {
    throw ConfigError(path + ": " + e.what());
  }
  return config_from_json(j, std::filesystem::path(path).stem().string());
}

void validate(const Config& c) {
  require(!c.name.empty(), "name must not be empty");
  require(finite(c.sim_time_s) && c.sim_time_s >= 1e-9 && c.sim_time_s <= 1e6,
          "sim_time_s must be in [1 ns, 1e6 s]");

  const auto& k = c.constellation;
  require(k.planes >= 1 && k.sats_per_plane >= 1, "constellation needs at least one satellite");
  require(static_cast<long long>(k.planes) * k.sats_per_plane <= 1'000'000,
          "constellation is too large");
  require(k.phasing >= 0 && k.phasing < k.planes, "constellation.phasing must be in [0, planes)");
  require(finite(k.altitude_km) && k.altitude_km >= 100 && k.altitude_km <= 40000,
          "constellation.altitude_km must be in [100, 40000]");
  require(finite(k.inclination_deg) && k.inclination_deg >= 0 && k.inclination_deg <= 180,
          "constellation.inclination_deg must be in [0, 180]");

  require(!(k.explicit_orbit && k.static_ecef), "explicit and static_ecef are mutually exclusive");
  if (k.explicit_orbit) {
    const auto& x = *k.explicit_orbit;
    require(k.planes == 1, "explicit orbit requires one plane");
    require(finite(x.raan_deg) && x.raan_deg >= -360 && x.raan_deg <= 360, "explicit RAAN out of range");
    require(finite(x.phase_deg) && x.phase_deg >= -360 && x.phase_deg <= 360, "explicit phase out of range");
    require(finite(x.start_epoch_s) && std::abs(x.start_epoch_s) <= 1e9, "explicit epoch out of range");
  }
  if (k.static_ecef) {
    require(finite(k.static_ecef->lat_deg) && std::abs(k.static_ecef->lat_deg) <= 90, "static latitude out of range");
    require(finite(k.static_ecef->lon_deg) && std::abs(k.static_ecef->lon_deg) <= 180, "static longitude out of range");
  }
  require(!c.ground.regions.empty(), "ground.regions must not be empty");
  long long station_count = 0;
  for (const auto& r : c.ground.regions) {
    require(finite(r.lat_deg) && r.lat_deg >= -90 && r.lat_deg <= 90,
            "region lat_deg must be in [-90, 90]");
    require(finite(r.lon_deg) && r.lon_deg >= -180 && r.lon_deg <= 180,
            "region lon_deg must be in [-180, 180]");
    require(finite(r.radius_km) && r.radius_km > 0, "region radius_km must be positive");
    require(r.count >= 0, "region count must be non-negative");
    station_count += r.count;
  }
  if (c.ground.stations) {
    station_count = static_cast<long long>(c.ground.stations->size());
    for (const auto& x : *c.ground.stations) {
      require(finite(x.lat_deg) && std::abs(x.lat_deg) <= 90, "station latitude out of range");
      require(finite(x.lon_deg) && std::abs(x.lon_deg) <= 180, "station longitude out of range");
      require(x.region >= 0 && static_cast<std::size_t>(x.region) < c.ground.regions.size(), "station region out of range");
    }
  }
  require(station_count >= 2 && station_count <= 1'000'000,
          "need between two and one million ground stations");
  require(finite(c.ground.min_gs_km) && c.ground.min_gs_km > 0, "ground.min_gs_km must be positive");

  require(finite(c.contact.step_s) && c.contact.step_s >= 1e-9 && c.contact.step_s <= 1e6,
          "contact.step_s must be in [1 ns, 1e6 s]");
  require(1 + (seconds_to_ns(c.sim_time_s) - 1) / seconds_to_ns(c.contact.step_s) <=
              std::numeric_limits<int>::max(), "too many contact steps");
  require(finite(c.contact.min_elev_deg) && c.contact.min_elev_deg > 0 &&
              c.contact.min_elev_deg < 90,
          "contact.min_elev_deg must be in (0, 90)");

  const auto& ch = c.channel;
  require(finite(ch.d_rx_m) && ch.d_rx_m > 0, "channel.d_rx_m must be positive");
  require(finite(ch.theta_rad) && ch.theta_rad > 0, "channel.theta_rad must be positive");
  require(finite(ch.t0) && ch.t0 > 0 && ch.t0 <= 1, "channel.t0 must be in (0, 1]");
  require(finite(ch.eta_det) && ch.eta_det > 0 && ch.eta_det <= 1,
          "channel.eta_det must be in (0, 1]");
  require(finite(ch.extra_loss_db) && ch.extra_loss_db >= 0,
          "channel.extra_loss_db must be non-negative");
  require(finite(ch.n_fiber) && ch.n_fiber >= 1, "channel.n_fiber must be at least 1");

  require(finite(c.source.rate_hz) && c.source.rate_hz > 0, "source.rate_hz must be positive");
  require(finite(c.source.f0) && c.source.f0 >= 0.25 && c.source.f0 <= 1,
          "source.f0 must be in [0.25, 1]");
  require(c.source.pairs_per_sat >= 1, "source.pairs_per_sat must be at least 1");

  const auto& st = c.station;
  require(finite(st.e_det) && st.e_det >= 0 && st.e_det <= 0.5, "station.e_det must be in [0, 0.5]");
  require(finite(st.t2_s), "station.t2_s must be finite");
  require(st.memories >= 1, "station.memories must be at least 1");
  require(finite(st.cutoff_ms) && st.cutoff_ms >= 1e-6 && st.cutoff_ms <= 1e9, "station.cutoff_ms must be positive");
  require(finite(st.p_swap) && st.p_swap >= 0 && st.p_swap <= 1, "station.p_swap must be in [0, 1]");

  require(c.engine.resort_period >= -1, "engine.resort_period must be -1 (auto) or >= 0");
  require(std::isfinite(c.engine.sticky_slack) && c.engine.sticky_slack >= 0,
          "engine.sticky_slack must be finite and >= 0");
  require(c.engine.chunk >= 0, "engine.chunk must be >= 0");
  require(c.engine.shards >= 0, "engine.shards must be >= 0");
  require(c.engine.spin_iters >= 0, "engine.spin_iters must be >= 0");
  require(finite(c.trace.max_ops_time_s) && c.trace.max_ops_time_s >= 0 && c.trace.max_ops_time_s <= 1e6, "trace.max_ops_time_s out of range");
  require(finite(c.trace.bin_ms) && c.trace.bin_ms >= 1e-6 && c.trace.bin_ms <= 1e9, "trace.bin_ms must be positive");
}

json to_json(const Config& c) {
  json regions = json::array();
  for (const auto& r : c.ground.regions) {
    regions.push_back({{"name", r.name},
                       {"lat_deg", r.lat_deg},
                       {"lon_deg", r.lon_deg},
                       {"radius_km", r.radius_km},
                       {"count", r.count}});
  }
  json out{
      {"name", c.name},
      {"mode", to_string(c.mode)},
      {"sim_time_s", c.sim_time_s},
      {"constellation",
       {{"planes", c.constellation.planes},
        {"sats_per_plane", c.constellation.sats_per_plane},
        {"phasing", c.constellation.phasing},
        {"altitude_km", c.constellation.altitude_km},
        {"inclination_deg", c.constellation.inclination_deg}}},
      {"ground", {{"regions", regions}, {"min_gs_km", c.ground.min_gs_km}}},
      {"contact", {{"step_s", c.contact.step_s}, {"min_elev_deg", c.contact.min_elev_deg}}},
      {"channel",
       {{"d_rx_m", c.channel.d_rx_m},
        {"theta_rad", c.channel.theta_rad},
        {"t0", c.channel.t0},
        {"eta_det", c.channel.eta_det},
        {"extra_loss_db", c.channel.extra_loss_db},
        {"n_fiber", c.channel.n_fiber}}},
      {"source",
       {{"rate_hz", c.source.rate_hz},
        {"f0", c.source.f0},
        {"pairs_per_sat", c.source.pairs_per_sat}}},
      {"station",
       {{"e_det", c.station.e_det},
        {"t2_s", c.station.t2_s},
        {"memories", c.station.memories},
        {"cutoff_ms", c.station.cutoff_ms},
        {"p_swap", c.station.p_swap}}},
      {"engine",
       {{"resort_period", c.engine.resort_period},
        {"chunk", c.engine.chunk},
        {"sticky_slack", c.engine.sticky_slack},
        {"shards", c.engine.shards},
        {"spin_iters", c.engine.spin_iters}}},
      {"trace", {{"bin_ms", c.trace.bin_ms}, {"max_ops_time_s", c.trace.max_ops_time_s}}},
  };
  if (c.constellation.explicit_orbit) {
    const auto& x = *c.constellation.explicit_orbit;
    out["constellation"]["explicit"] = {{"raan_deg", x.raan_deg}, {"phase_deg", x.phase_deg}, {"start_epoch_s", x.start_epoch_s}};
  }
  if (c.constellation.static_ecef) {
    const auto& x = *c.constellation.static_ecef;
    out["constellation"]["static_ecef"] = {{"lat_deg", x.lat_deg}, {"lon_deg", x.lon_deg}};
  }
  if (c.ground.stations) {
    out["ground"]["stations"] = json::array();
    for (const auto& x : *c.ground.stations)
      out["ground"]["stations"].push_back({{"lat_deg", x.lat_deg}, {"lon_deg", x.lon_deg}, {"region", x.region}});
  }
  return out;
}

std::uint64_t fnv1a64(const std::string& bytes) {
  std::uint64_t h = 0xcbf29ce484222325ull;
  for (unsigned char b : bytes) {
    h ^= b;
    h *= 0x100000001b3ull;
  }
  return h;
}

std::string config_hash(const Config& c) {
  char buf[17];
  std::snprintf(buf, sizeof buf, "%016llx",
                static_cast<unsigned long long>(fnv1a64(to_json(c).dump())));
  return buf;
}

}  // namespace nosig
