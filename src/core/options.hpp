// Command-line options of the nosig binary and the variant enums (AGENTS.md "Variants").
#pragma once

#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>

namespace nosig {

struct CliError : std::runtime_error {
  using std::runtime_error::runtime_error;
};

enum class EngineKind { Serial, Parallel };
enum class StoreKind { Serial, OrderFree, Central, Sharded, GlobalLock };
enum class SchedKind { None, StaticGeo, StaticSa, StaticOracle, Dynamic, DynamicClaim };  // None: serial engine
enum class ObsMode { Deferred, Naive };

const char* to_string(EngineKind e);
const char* to_string(StoreKind s);
const char* to_string(SchedKind s);
const char* to_string(ObsMode o);

struct Options {
  std::string config_path;
  EngineKind engine = EngineKind::Serial;
  StoreKind store = StoreKind::Serial;       // default: serial for the serial engine,
                                             // orderfree for the parallel engine
  SchedKind sched = SchedKind::None;         // default: dynamic for the parallel engine
  ObsMode obs = ObsMode::Deferred;
  int threads = 1;
  std::uint64_t seed = 1;
  std::optional<double> sim_time_s;          // overrides the config
  std::string out;                           // JSONL file to append to; empty = stdout
  std::string trace_dir;                     // empty = no trace
  std::string oracle_load;                   // per-LP event totals of a pilot run (static-oracle)
  bool pin = true;                           // pin worker threads to physical cores
  bool pilot = false; // collect station-pair weights for placement pilots
  bool serial_legacy_heap = false; // C++ test/benchmark hook; no CLI option
  bool help = false;
};

// Parses argv and rejects invalid combinations:
//   - the serial engine requires --store serial, --threads 1 and no --sched;
//   - the parallel engine forbids --store serial.
// Throws CliError with a message for the user.
Options parse_cli(int argc, const char* const* argv);

std::string usage();

}  // namespace nosig
