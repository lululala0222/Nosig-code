// Result line: one JSON object per run, appended to a JSONL file.
// The schema is documented in docs/RESULT_SCHEMA.md; bump kResultSchema when it changes.
#pragma once

#include <cstdint>
#include <string>

#include <nlohmann/json.hpp>

#include "core/config.hpp"
#include "core/options.hpp"

namespace nosig {

inline constexpr int kResultSchema = 1;

// Wall-clock seconds summed over all worker threads (serial engine: `event` and `observe` are non-zero).
struct PhaseTimes {
  double event = 0.0;     // handling events (phase A), excluding lock waits
  double lock = 0.0;      // waiting for a pair lock, the global lock, or a store manager
  double barrier = 0.0;   // waiting at the two barriers
  double drain = 0.0;     // moving events from outboxes into LP queues (phase B)
  double observe = 0.0;   // evaluating deferred observations and reclaiming pair states
  double sched = 0.0;     // scheduler work (sorting, claiming LPs)
};

struct RunResult {
  // what ran
  std::string config_name;
  std::string config_hash;
  std::string config_file;
  std::string mode;
  EngineKind engine = EngineKind::Serial;
  StoreKind store = StoreKind::Serial;
  SchedKind sched = SchedKind::None;
  ObsMode obs = ObsMode::Deferred;
  int threads = 1;
  bool pinned = false;
  std::uint64_t seed = 1;
  double sim_time_s = 0.0;
  // what happened
  double wall_s = 0.0;                // simulation loop only (setup and contact plan excluded)
  double setup_s = 0.0;
  std::uint64_t events = 0;
  std::uint64_t windows = 0;
  std::int64_t lookahead_ns = 0;
  PhaseTimes phase;
  nlohmann::json metrics = nlohmann::json::object();
  nlohmann::json extra = nlohmann::json::object();  // engine-specific details (per-thread times, ...)
};

// Fills the "what ran" part from the options and the (already overridden) config.
RunResult make_run_result(const Options& opt, const Config& cfg);

// Adds git hash, hostname, compiler flags, timestamp and the schema version.
nlohmann::json to_json(const RunResult& r);

// Appends `line` plus '\n' with a single O_APPEND write, so concurrent runs writing to the
// same file never interleave. Creates parent directories. Empty path = stdout.
void append_jsonl(const std::string& path, const nlohmann::json& line);

std::string hostname();

}  // namespace nosig
