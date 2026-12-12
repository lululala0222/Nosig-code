#include "core/options.hpp"

#include <cerrno>
#include <cmath>
#include <cstdlib>
#include <string_view>

namespace nosig {

const char* to_string(EngineKind e) { return e == EngineKind::Serial ? "serial" : "parallel"; }

const char* to_string(StoreKind s) {
  switch (s) {
    case StoreKind::Serial: return "serial";
    case StoreKind::OrderFree: return "orderfree";
    case StoreKind::Central: return "central";
    case StoreKind::Sharded: return "sharded";
    case StoreKind::GlobalLock: return "globallock";
  }
  return "?";
}

const char* to_string(SchedKind s) {
  switch (s) {
    case SchedKind::None: return "none";
    case SchedKind::StaticGeo: return "static-geo";
    case SchedKind::StaticSa: return "static-sa";
    case SchedKind::StaticOracle: return "static-oracle";
    case SchedKind::Dynamic: return "dynamic";
    case SchedKind::DynamicClaim: return "dynamic-claim";
  }
  return "?";
}

const char* to_string(ObsMode o) { return o == ObsMode::Deferred ? "deferred" : "naive"; }

std::string usage() {
  return "usage: nosig --config FILE [options]\n"
         "  --config FILE        scenario JSON (required)\n"
         "  --engine E           serial | parallel                         (default serial)\n"
         "  --store S            serial | orderfree | central | sharded | globallock\n"
         "                       (default: serial for the serial engine, orderfree otherwise)\n"
         "  --sched P            static-geo | static-sa | static-oracle | dynamic | dynamic-claim\n"
         "                       (parallel engine only; default dynamic)\n"
         "  --obs O              deferred | naive                          (default deferred)\n"
         "  --threads N          worker threads                            (default 1)\n"
         "  --seed N             global seed                               (default 1)\n"
         "  --sim-time SECONDS   overrides sim_time_s of the config\n"
         "  --out FILE           append one JSON result line to FILE (default: stdout)\n"
         "  --trace DIR          write traces to DIR\n"
         "  --oracle-load FILE   per-LP event totals of a pilot run (static-oracle/static-sa; SA also needs .sa.json)\n"
         "  --pilot             collect station-pair placement statistics (serial)\n"
         "  --no-pin             do not pin worker threads to cores\n"
         "  --help\n";
}

namespace {

EngineKind parse_engine(const std::string& v) {
  if (v == "serial") return EngineKind::Serial;
  if (v == "parallel") return EngineKind::Parallel;
  throw CliError("--engine: expected serial or parallel, got \"" + v + "\"");
}

StoreKind parse_store(const std::string& v) {
  if (v == "serial") return StoreKind::Serial;
  if (v == "orderfree") return StoreKind::OrderFree;
  if (v == "central") return StoreKind::Central;
  if (v == "sharded") return StoreKind::Sharded;
  if (v == "globallock") return StoreKind::GlobalLock;
  throw CliError("--store: expected serial, orderfree, central, sharded or globallock, got \"" +
                 v + "\"");
}

SchedKind parse_sched(const std::string& v) {
  if (v == "static-geo") return SchedKind::StaticGeo;
  if (v == "static-sa") return SchedKind::StaticSa;
  if (v == "static-oracle") return SchedKind::StaticOracle;
  if (v == "dynamic") return SchedKind::Dynamic;
  if (v == "dynamic-claim") return SchedKind::DynamicClaim;
  throw CliError("--sched: expected static-geo, static-sa, static-oracle, dynamic or dynamic-claim, got \"" + v +
                 "\"");
}

ObsMode parse_obs(const std::string& v) {
  if (v == "deferred") return ObsMode::Deferred;
  if (v == "naive") return ObsMode::Naive;
  throw CliError("--obs: expected deferred or naive, got \"" + v + "\"");
}

std::uint64_t parse_u64(const std::string& flag, const std::string& v) {
  if (v.empty() || v[0] == '-' || v[0] == '+') {
    throw CliError(flag + ": expected a non-negative integer, got \"" + v + "\"");
  }
  errno = 0;
  char* end = nullptr;
  const unsigned long long x = std::strtoull(v.c_str(), &end, 10);
  if (errno != 0 || end == v.c_str() || *end != '\0') {
    throw CliError(flag + ": expected a non-negative integer, got \"" + v + "\"");
  }
  return x;
}

double parse_double(const std::string& flag, const std::string& v) {
  errno = 0;
  char* end = nullptr;
  const double x = std::strtod(v.c_str(), &end);
  if (errno != 0 || end == v.c_str() || *end != '\0' || !std::isfinite(x)) {
    throw CliError(flag + ": expected a number, got \"" + v + "\"");
  }
  return x;
}

}  // namespace

Options parse_cli(int argc, const char* const* argv) {
  Options o;
  bool store_given = false;
  bool sched_given = false;

  for (int i = 1; i < argc; ++i) {
    std::string arg = argv[i];
    std::string flag = arg;
    std::optional<std::string> inline_value;
    if (arg.rfind("--", 0) == 0) {
      const auto eq = arg.find('=');
      if (eq != std::string::npos) {
        flag = arg.substr(0, eq);
        inline_value = arg.substr(eq + 1);
      }
    }
    auto value = [&]() -> std::string {
      if (inline_value) return *inline_value;
      if (i + 1 >= argc) throw CliError(flag + ": missing value");
      return argv[++i];
    };
    auto no_value = [&] {
      if (inline_value) throw CliError(flag + ": takes no value");
    };

    if (flag == "--help" || flag == "-h") {
      no_value();
      o.help = true;
    } else if (flag == "--config") {
      o.config_path = value();
    } else if (flag == "--engine") {
      o.engine = parse_engine(value());
    } else if (flag == "--store") {
      o.store = parse_store(value());
      store_given = true;
    } else if (flag == "--sched") {
      o.sched = parse_sched(value());
      sched_given = true;
    } else if (flag == "--obs") {
      o.obs = parse_obs(value());
    } else if (flag == "--threads") {
      const std::uint64_t n = parse_u64(flag, value());
      if (n < 1 || n > 4096) throw CliError("--threads: must be between 1 and 4096");
      o.threads = static_cast<int>(n);
    } else if (flag == "--seed") {
      o.seed = parse_u64(flag, value());
    } else if (flag == "--sim-time") {
      const double s = parse_double(flag, value());
      if (!(s > 0)) throw CliError("--sim-time: must be positive");
      o.sim_time_s = s;
    } else if (flag == "--out") {
      o.out = value();
    } else if (flag == "--trace") {
      o.trace_dir = value();
    } else if (flag == "--oracle-load") {
      o.oracle_load = value();
#ifdef NOSIG_TEST_HOOKS
    } else if (flag == "--test-legacy-heap") {
      no_value(); o.serial_legacy_heap=true;
#endif
    } else if (flag == "--pilot") {
      no_value(); o.pilot=true;
    } else if (flag == "--no-pin") {
      no_value();
      o.pin = false;
    } else {
      throw CliError("unknown argument \"" + arg + "\"");
    }
  }

  if (o.help) return o;
  if (o.config_path.empty()) throw CliError("--config is required");

  if (o.engine == EngineKind::Serial) {
    if (store_given && o.store != StoreKind::Serial) {
      throw CliError(std::string("--engine serial requires --store serial (got ") +
                     to_string(o.store) + ")");
    }
    if (sched_given) throw CliError("--sched is only meaningful with --engine parallel");
    if (o.threads != 1) throw CliError("--engine serial requires --threads 1");
    o.store = StoreKind::Serial;
    o.sched = SchedKind::None;
  } else {
    if (!o.trace_dir.empty()) throw CliError("--trace is supported only by the serial engine");
    if (store_given && o.store == StoreKind::Serial) {
      throw CliError("--engine parallel cannot use --store serial (it has no locks)");
    }
    if (!store_given) o.store = StoreKind::OrderFree;
    if (!sched_given) o.sched = SchedKind::Dynamic;
    if ((o.sched == SchedKind::StaticOracle || o.sched == SchedKind::StaticSa) && o.oracle_load.empty()) {
      throw CliError("--sched static-oracle/static-sa requires --oracle-load FILE (from a pilot run)");
    }
  }
  return o;
}

}  // namespace nosig
