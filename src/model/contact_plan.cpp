#include "model/contact_plan.hpp"

#include <algorithm>
#include <bit>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <limits>
#include <numbers>
#include <sstream>
#include <stdexcept>
#include <string_view>

#include <unistd.h>

namespace nosig {
namespace {

// Bump the magic on any change to geometry, sampling, or the binary representation.
constexpr std::string_view kMagic = "NOSIGCP1";

std::string identity(const Config& c, std::uint64_t seed) {
  const auto full = to_json(c);
  nlohmann::json key{{"seed", seed}};
  for (const char* field : {"constellation", "ground", "contact", "channel", "sim_time_s"}) {
    key[field] = full.at(field);
  }
  return key.dump();
}

std::string hex_hash(const std::string& s) {
  std::ostringstream out;
  out << std::hex << std::setfill('0') << std::setw(16) << fnv1a64(s);
  return out.str();
}

// Explicit little-endian scalars: no raw structs, padding bytes, or native-size integers.
template <class U> void put(std::string& bytes, U value) {
  for (std::size_t b = 0; b < sizeof(U); ++b) {
    bytes.push_back(static_cast<char>(value & 0xff));
    value >>= 8;
  }
}
void put_double(std::string& bytes, double value) { put(bytes, std::bit_cast<std::uint64_t>(value)); }

class Reader {
 public:
  explicit Reader(const std::string& bytes) : bytes_(bytes) {}
  std::string_view take(std::size_t n) {
    if (n > bytes_.size() - pos_) throw std::runtime_error("truncated contact cache");
    const std::string_view part(bytes_.data() + pos_, n);
    pos_ += n;
    return part;
  }
  template <class U> U get() {
    const auto part = take(sizeof(U));
    U value = 0;
    for (std::size_t b = 0; b < sizeof(U); ++b) {
      value |= static_cast<U>(static_cast<unsigned char>(part[b])) << (8 * b);
    }
    return value;
  }
  double real() { return std::bit_cast<double>(get<std::uint64_t>()); }
 private:
  const std::string& bytes_;
  std::size_t pos_ = 0;
};

}  // namespace

ContactPlan ContactPlan::setup(const Config& c, std::uint64_t seed) {
  validate(c);
  ContactPlan plan;
  plan.step_ns_ = seconds_to_ns(c.contact.step_s);
  plan.end_ns_ = seconds_to_ns(c.sim_time_s);
  const auto steps = 1 + (plan.end_ns_ - 1) / plan.step_ns_;
  if (steps > std::numeric_limits<int>::max()) throw ConfigError("too many contact steps");
  plan.steps_ = static_cast<int>(steps);
  plan.satellites_ = c.num_satellites();
  plan.n_fiber_ = c.channel.n_fiber;
  const double photon_s = c.constellation.altitude_km * 1000 / kSpeedOfLight;
  const double fiber_s = c.ground.min_gs_km * 1000 * c.channel.n_fiber / kSpeedOfLight;
  // Floor the lower bound; actual propagation delays are rounded to nearest ns.
  const double bound_s = c.mode == Mode::Memory ? std::min(photon_s, fiber_s) : photon_s;
  plan.lookahead_ns_ = static_cast<sim_time_t>(std::floor(bound_s * 1e9));
  if (plan.lookahead_ns_ < 1) throw ConfigError("contact lookahead must be at least one ns");
  plan.stations_ = place_stations(c, seed);
  const std::size_t n = plan.stations_.size();
  plan.distances_.resize(n * n);
  for (std::size_t a = 0; a < n; ++a) {
    for (std::size_t b = 0; b < a; ++b) {
      const double distance = great_circle_m(plan.stations_[a], plan.stations_[b]);
      plan.distances_[a * n + b] = plan.distances_[b * n + a] = distance;
    }
  }
  return plan;
}

void ContactPlan::sample(const Config& c, std::uint64_t seed) {
  const Constellation constellation(c, seed);
  const double threshold = c.contact.min_elev_deg * std::numbers::pi / 180;
  offsets_.clear();
  offsets_.reserve(static_cast<std::size_t>(satellites_) * steps_ + 1);
  visible_.clear();
  const double min_sine = std::sin(threshold);
  for (int sat = 0; sat < satellites_; ++sat) {
    for (int step = 0; step < steps_; ++step) {
      offsets_.push_back(visible_.size());
      const Vec3 position = constellation.ecef(sat, (step * step_ns_) / 1e9);
      for (std::size_t station = 0; station < stations_.size(); ++station) {
        const Vec3 ground = stations_[station].ecef;
        const Vec3 delta{position.x - ground.x, position.y - ground.y, position.z - ground.z};
        const double dot = delta.x * ground.x + delta.y * ground.y + delta.z * ground.z;
        if (dot <= 0) continue;  // Below horizon; most pairs need no sqrt/asin.
        const double slant = std::sqrt(delta.x * delta.x + delta.y * delta.y + delta.z * delta.z);
        const double radius = std::sqrt(ground.x * ground.x + ground.y * ground.y +
                                        ground.z * ground.z);
        if (dot / (slant * radius) < min_sine) continue;
        // Use the public look() for final inclusion, so both interfaces agree at the boundary.
        const auto angle = look(ground, position);
        if (angle.elevation_rad >= threshold) {
          visible_.push_back({static_cast<std::uint32_t>(station), downlink_eta(c.channel, angle),
                              angle.slant_m});
        }
      }
    }
  }
  offsets_.push_back(visible_.size());
}

void ContactPlan::finish() {
  const std::size_t pairs = static_cast<std::size_t>(satellites_) * stations_.size();
  interval_offsets_.assign(pairs + 1, 0);
  // Two passes build pair-major interval CSR without one vector allocation per pair.
  auto scan = [&](auto emit) {
    std::vector<int> starts(stations_.size(), -1);
    std::vector<int> last(stations_.size(), -2);
    for (int sat = 0; sat < satellites_; ++sat) {
      std::fill(starts.begin(), starts.end(), -1);
      std::fill(last.begin(), last.end(), -2);
      for (int step = 0; step < steps_; ++step) {
        for (const auto& v : visible(sat, step)) {
          const auto station = v.station;
          if (last[station] != step - 1) {
            if (starts[station] >= 0) {
              emit(static_cast<std::size_t>(sat) * stations_.size() + station,
                   ContactInterval{starts[station] * step_ns_, (last[station] + 1) * step_ns_});
            }
            starts[station] = step;
          }
          last[station] = step;
        }
      }
      for (std::size_t station = 0; station < stations_.size(); ++station) {
        if (starts[station] >= 0) {
          emit(static_cast<std::size_t>(sat) * stations_.size() + station,
               ContactInterval{starts[station] * step_ns_,
                               std::min(end_ns_, (last[station] + 1) * step_ns_)});
        }
      }
    }
  };
  scan([&](std::size_t pair, ContactInterval) { ++interval_offsets_[pair + 1]; });
  for (std::size_t pair = 0; pair < pairs; ++pair) {
    interval_offsets_[pair + 1] += interval_offsets_[pair];
  }
  intervals_.resize(interval_offsets_.back());
  auto cursor = interval_offsets_;
  scan([&](std::size_t pair, ContactInterval interval) { intervals_[cursor[pair]++] = interval; });
}

ContactPlan ContactPlan::build(const Config& c, std::uint64_t seed) {
  auto plan = setup(c, seed);
  plan.sample(c, seed);
  plan.finish();
  return plan;
}

ContactPlan ContactPlan::make(const Config& c, std::uint64_t seed) {
  auto plan = setup(c, seed);
  const auto path = cache_path(c, seed);
  const auto id = identity(c, seed);
  if (plan.load_cache(path, id, c)) {
    plan.cached_ = true;
  } else {
    plan.sample(c, seed);
    plan.save_cache(path, id);
  }
  plan.finish();
  return plan;
}

std::span<const Visible> ContactPlan::visible(int sat, int step) const {
  if (sat < 0 || sat >= satellites_ || step < 0 || step >= steps_) {
    throw std::out_of_range("contact sample index");
  }
  const std::size_t row = static_cast<std::size_t>(sat) * steps_ + step;
  return std::span<const Visible>(visible_).subspan(offsets_[row], offsets_[row + 1] - offsets_[row]);
}

std::size_t ContactPlan::pair_index(int sat, int station) const {
  if (sat < 0 || sat >= satellites_ || station < 0 || station >= num_stations()) {
    throw std::out_of_range("contact pair index");
  }
  return static_cast<std::size_t>(sat) * stations_.size() + station;
}

std::span<const ContactInterval> ContactPlan::intervals(int sat, int station) const {
  const auto pair = pair_index(sat, station);
  return std::span<const ContactInterval>(intervals_).subspan(
      interval_offsets_[pair], interval_offsets_[pair + 1] - interval_offsets_[pair]);
}

double ContactPlan::station_distance_m(int a, int b) const {
  if (a < 0 || a >= num_stations() || b < 0 || b >= num_stations()) {
    throw std::out_of_range("ground station index");
  }
  return distances_[static_cast<std::size_t>(a) * stations_.size() + b];
}

sim_time_t ContactPlan::photon_delay_ns(double slant_m) {
  if (!std::isfinite(slant_m) || slant_m < 0 ||
      (slant_m / kSpeedOfLight) * 1e9 >= static_cast<double>(kTimeNever)) {
    throw std::invalid_argument("invalid photon slant range");
  }
  return seconds_to_ns(slant_m / kSpeedOfLight);
}

sim_time_t ContactPlan::fiber_delay_ns(int a, int b) const {
  return photon_delay_ns(station_distance_m(a, b) * n_fiber_);
}

std::string ContactPlan::cache_key(const Config& c, std::uint64_t seed) {
  return hex_hash(identity(c, seed));
}

std::filesystem::path ContactPlan::cache_path(const Config& c, std::uint64_t seed) {
  const char* env = std::getenv("NOSIG_CACHE_DIR");
  // CMake globs sources as absolute paths, so this is independent of the process cwd.
  const auto dir = env && *env ? std::filesystem::path(env) :
      std::filesystem::path(__FILE__).parent_path().parent_path().parent_path() / "cache";
  return dir / (cache_key(c, seed) + ".contacts.bin");
}

bool ContactPlan::load_cache(const std::filesystem::path& path, const std::string& id,
                             const Config& c) {
  std::error_code ec;
  const auto file_size = std::filesystem::file_size(path, ec);
  const std::uint64_t rows = static_cast<std::uint64_t>(satellites_) * steps_;
  const std::uint64_t base_size = 8 + 4 + id.size() + 8 + (rows + 1) * 8 + 8;
  const std::uint64_t max_entries = rows * stations_.size();
  if (ec || file_size < base_size || file_size > base_size + max_entries * 20 ||
      file_size > static_cast<std::uint64_t>(std::numeric_limits<std::streamsize>::max())) return false;
  std::ifstream in(path, std::ios::binary);
  if (!in) return false;
  std::string bytes(static_cast<std::size_t>(file_size), '\0');
  if (!in.read(bytes.data(), static_cast<std::streamsize>(bytes.size()))) return false;
  try {
    Reader trailer(bytes);
    trailer.take(bytes.size() - 8);
    if (trailer.get<std::uint64_t>() != fnv1a64(bytes.substr(0, bytes.size() - 8))) return false;
    Reader reader(bytes);
    if (reader.take(kMagic.size()) != kMagic) return false;
    if (reader.get<std::uint32_t>() != id.size() || reader.take(id.size()) != id) return false;
    const auto count = reader.get<std::uint64_t>();
    if (count > max_entries || file_size != base_size + count * 20) return false;
    offsets_.resize(rows + 1);
    for (auto& offset : offsets_) offset = reader.get<std::uint64_t>();
    if (offsets_.front() != 0 || offsets_.back() != count) return false;
    for (std::size_t row = 0; row < rows; ++row) {
      if (offsets_[row] > offsets_[row + 1] || offsets_[row + 1] - offsets_[row] > stations_.size()) {
        return false;
      }
    }
    visible_.resize(count);
    const double altitude = c.constellation.altitude_km * 1000;
    for (auto& v : visible_) {
      v.station = reader.get<std::uint32_t>();
      v.eta = reader.real();
      v.slant_m = reader.real();
      if (v.station >= stations_.size() || !std::isfinite(v.eta) || v.eta < 0 || v.eta > 1 ||
          !std::isfinite(v.slant_m) || v.slant_m < altitude - 1e-7 ||
          v.slant_m > altitude + 2 * kEarthRadiusM) return false;
    }
    for (std::size_t row = 0; row < rows; ++row) {
      for (auto i = offsets_[row] + 1; i < offsets_[row + 1]; ++i) {
        if (visible_[i - 1].station >= visible_[i].station) return false;
      }
    }
    return true;
  } catch (const std::runtime_error&) {
    return false;
  }
}

void ContactPlan::save_cache(const std::filesystem::path& path, const std::string& id) const {
  std::error_code ec;
  std::filesystem::create_directories(path.parent_path(), ec);
  if (ec) return;  // Caching is an optimization; read-only/full directories are harmless.
  std::string bytes(kMagic);
  put(bytes, static_cast<std::uint32_t>(id.size()));
  bytes += id;
  put(bytes, static_cast<std::uint64_t>(visible_.size()));
  for (const auto offset : offsets_) put(bytes, offset);
  for (const auto& v : visible_) {
    put(bytes, v.station);
    put_double(bytes, v.eta);
    put_double(bytes, v.slant_m);
  }
  put(bytes, fnv1a64(bytes));
  std::string temporary = path.string() + ".tmp.XXXXXX";
  const int fd = ::mkstemp(temporary.data());
  if (fd < 0) return;
  std::size_t written = 0;
  while (written < bytes.size()) {
    const auto n = ::write(fd, bytes.data() + written, bytes.size() - written);
    if (n <= 0) break;
    written += static_cast<std::size_t>(n);
  }
  const bool closed = ::close(fd) == 0;
  if (written == bytes.size() && closed) std::filesystem::rename(temporary, path, ec);
  // Only remove our own unique temporary file. A successful rename already removed it.
  std::filesystem::remove(temporary, ec);
}

}  // namespace nosig
