#include "model/trace.hpp"
#include <filesystem>
#include <stdexcept>
#include <fstream>
#include <cmath>
#include <numbers>
#include <nlohmann/json.hpp>
namespace nosig {
namespace {
std::string quote(const std::string& s) {
  std::string q = "'";
  for (char c : s) q += c == '\'' ? "'\\''" : std::string(1, c);
  return q + "'";
}
FILE* gzip(const std::filesystem::path& p) {
  FILE* f = popen(("gzip -1 > " + quote(p.string())).c_str(), "w");
  if (!f) throw std::runtime_error("cannot open gzip trace " + p.string());
  return f;
}
}
Trace::Trace(const std::string& dir, const Config& c, const ContactPlan& p, std::uint64_t seed)
    : bin_ns_(seconds_to_ns(c.trace.bin_ms * 1e-3)),
      max_ops_ns_(c.trace.max_ops_time_s == 0 ? kTimeNever : seconds_to_ns(c.trace.max_ops_time_s)),
      bin_counts_(c.num_satellites() + c.num_stations()), window_counts_(bin_counts_.size()),
      lookahead_ns_(p.lookahead_ns()) {
  try {
    std::filesystem::create_directories(dir);
    const std::filesystem::path d(dir);
    ops_ = gzip(d / "ops.csv.gz"); bins_ = gzip(d / "lp_bins.csv.gz");
    windows_ = gzip(d / "window_bins.csv.gz");
    std::fputs("lp,window,events\n", windows_);
    std::ofstream meta(d / "trace.json");
    meta << nlohmann::json{{"lookahead_ns",lookahead_ns_},{"bin_ns",bin_ns_},
      {"sim_time_ns",p.sim_time_ns()},{"ops_end_ns",std::min(max_ops_ns_,p.sim_time_ns())},
      {"seed",seed},{"num_lps",bin_counts_.size()},{"config_hash",config_hash(c)}}.dump(2) << '\n';
    meta.close();
    if (!meta) throw std::runtime_error("cannot write trace.json");
    obs_ = gzip(d / "obs.csv.gz"); naive_ = gzip(d / "naive.csv.gz");
    std::fputs("time_ns,lp,op,uid,uid2,uid3\n", ops_);
    std::fputs("lp,bin,events\n", bins_);
    std::fputs("uid,delivered,fidelity_deferred\n", obs_);
    std::fputs("uid,lp,time_ns,fidelity_naive\n", naive_);
    FILE* lps = std::fopen((d / "lps.csv").c_str(), "w");
    if (!lps) throw std::runtime_error("cannot write lps.csv");
    std::fputs("lp,kind,region,index_in_region,lat_deg,lon_deg,role\n", lps);
    const Constellation constellation(c,seed);
    for (int i = 0; i < c.num_satellites(); ++i) {
      const auto pos = constellation.ecef(i,0);
      const double lat = std::atan2(pos.z,std::hypot(pos.x,pos.y))*180/std::numbers::pi;
      const double lon = std::atan2(pos.y,pos.x)*180/std::numbers::pi;
      std::fprintf(lps, "%d,satellite,-1,%d,%.17g,%.17g,source\n", i,i,lat,lon);
    }
    for (int i = 0; i < c.num_stations(); ++i) {
      const auto& s = p.stations()[i];
      const char* role = c.mode == Mode::Direct ? "direct" : (s.index_in_region % 2 == 0 ? "hub" : "leaf");
      std::fprintf(lps, "%d,station,%d,%d,%.17g,%.17g,%s\n", c.num_satellites()+i,
                   s.region, s.index_in_region, s.lat_deg, s.lon_deg, role);
    }
    if (std::fclose(lps)) throw std::runtime_error("cannot finish lps.csv");
  } catch (...) {
    for (FILE* f : {ops_, bins_, obs_, naive_, windows_}) if (f) pclose(f);
    throw;
  }
}
Trace::~Trace() {
  for (FILE* f : {ops_, bins_, obs_, naive_, windows_}) if (f) pclose(f);
}
void Trace::op(sim_time_t t, lp_id_t lp, const char* name, std::uint64_t a, std::uint64_t b, std::uint64_t c) {
  if (t < max_ops_ns_) std::fprintf(ops_, "%lld,%u,%s,%llu,%llu,%llu\n", static_cast<long long>(t), lp, name,
                                  static_cast<unsigned long long>(a), static_cast<unsigned long long>(b), static_cast<unsigned long long>(c));
}
void Trace::flush_bin() {
  for (std::size_t i = 0; i < bin_counts_.size(); ++i) {
    if (bin_counts_[i]) std::fprintf(bins_, "%zu,%lld,%llu\n", i, static_cast<long long>(current_bin_), static_cast<unsigned long long>(bin_counts_[i]));
    bin_counts_[i] = 0;
  }
}
void Trace::flush_window() {
  for (std::size_t i = 0; i < window_counts_.size(); ++i) {
    if (window_counts_[i]) std::fprintf(windows_, "%zu,%lld,%llu\n", i,
      static_cast<long long>(current_window_), static_cast<unsigned long long>(window_counts_[i]));
    window_counts_[i] = 0;
  }
}
void Trace::event(const Event& e) {
  if (e.time < max_ops_ns_) {
    const auto window = e.time / lookahead_ns_;
    if (window != current_window_) { flush_window(); current_window_ = window; }
    ++window_counts_[e.dst];
  }
  const auto bin = e.time / bin_ns_;
  if (bin != current_bin_) { flush_bin(); current_bin_ = bin; }
  ++bin_counts_[e.dst];
}
void Trace::observation(std::uint64_t uid, const Observation& o) {
  if (o.delivered) std::fprintf(obs_, "%llu,1,%.17g\n", static_cast<unsigned long long>(uid), o.fidelity);
}
void Trace::naive(std::uint64_t uid, lp_id_t lp, sim_time_t t, double f) {
  std::fprintf(naive_, "%llu,%u,%lld,%.17g\n", static_cast<unsigned long long>(uid), lp, static_cast<long long>(t), f);
}
void Trace::close() {
  flush_bin(); flush_window();
  bool failed = false;
  for (FILE** f : {&ops_, &bins_, &obs_, &naive_, &windows_}) {
    if (*f) { failed |= std::ferror(*f) != 0; failed |= pclose(*f) != 0; *f = nullptr; }
  }
  if (failed) throw std::runtime_error("trace gzip write failed");
}
} // namespace nosig
