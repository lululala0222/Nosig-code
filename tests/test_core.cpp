// P0: configuration, command line, result line and RNG.
#include <doctest/doctest.h>

#include <cstdio>
#include <filesystem>
#include <fstream>
#include <limits>
#include <string>
#include <vector>

#include <unistd.h>

#include "core/config.hpp"
#include "core/options.hpp"
#include "core/result.hpp"
#include "core/rng.hpp"
#include "core/types.hpp"

using namespace nosig;
using nlohmann::json;

namespace {

Options parse(std::vector<const char*> args) {
  args.insert(args.begin(), "nosig");
  return parse_cli(static_cast<int>(args.size()), args.data());
}

std::string source_path(const std::string& rel) { return std::string(NOSIG_SOURCE_DIR) + "/" + rel; }

}  // namespace

TEST_CASE("placeholder: the test harness runs") { CHECK(1 + 1 == 2); }

TEST_CASE("time conversion rounds to the nearest nanosecond") {
  CHECK(seconds_to_ns(1.0) == kNsPerSec);
  CHECK(seconds_to_ns(0.05) == 50 * kNsPerMs);
  CHECK(seconds_to_ns(1.83e-3) == 1'830'000);
}

TEST_CASE("rng: same (seed, stream) gives the same sequence; different streams differ") {
  Rng a(7, 3), b(7, 3), c(7, 4), d(8, 3);
  bool differs_stream = false, differs_seed = false;
  for (int i = 0; i < 1000; ++i) {
    const auto x = a.next();
    CHECK(x == b.next());
    differs_stream |= (x != c.next());
    differs_seed |= (x != d.next());
  }
  CHECK(differs_stream);
  CHECK(differs_seed);
}

TEST_CASE("rng: every helper consumes exactly one draw") {
  Rng r(1, 0);
  r.uniform();
  CHECK(r.draws() == 1);
  r.uniform_pos();
  CHECK(r.draws() == 2);
  r.exponential(3.0);
  CHECK(r.draws() == 3);
  r.below(10);
  CHECK(r.draws() == 4);
  r.bernoulli(0.0);  // also when the answer is certain
  r.bernoulli(1.0);
  CHECK(r.draws() == 6);
}

TEST_CASE("rng: ranges and rough moments") {
  Rng r(42, 1);
  const int n = 200000;
  double sum = 0, sum_exp = 0;
  std::vector<int> hist(7, 0);
  for (int i = 0; i < n; ++i) {
    const double u = r.uniform();
    REQUIRE(u >= 0.0);
    REQUIRE(u < 1.0);
    sum += u;
    const double p = r.uniform_pos();
    REQUIRE(p > 0.0);
    REQUIRE(p <= 1.0);
    sum_exp += r.exponential(4.0);
    const auto k = r.below(7);
    REQUIRE(k < 7);
    ++hist[k];
  }
  CHECK(sum / n == doctest::Approx(0.5).epsilon(0.01));
  CHECK(sum_exp / n == doctest::Approx(0.25).epsilon(0.02));
  for (int h : hist) CHECK(h == doctest::Approx(n / 7.0).epsilon(0.05));
}

TEST_CASE("config: defaults match the paper's scenario table") {
  const Config c = config_from_json(json::object(), "x");
  CHECK(c.name == "x");
  CHECK(c.mode == Mode::Direct);
  CHECK(c.constellation.altitude_km == 550.0);
  CHECK(c.constellation.inclination_deg == 53.0);
  CHECK(c.ground.regions.size() == 4);
  CHECK(c.ground.min_gs_km == 200.0);
  CHECK(c.contact.min_elev_deg == 20.0);
  CHECK(c.channel.d_rx_m == 1.0);
  CHECK(c.channel.theta_rad == 10e-6);
  CHECK(c.channel.t0 == 0.8);
  CHECK(c.channel.eta_det == 0.5);
  CHECK(c.source.f0 == 0.98);
  CHECK(c.source.pairs_per_sat == 2);
  CHECK(c.station.t2_s == 1.0);
  CHECK(c.station.memories == 16);
  CHECK(c.station.cutoff_ms == 50.0);
  CHECK(c.station.p_swap == 0.5);
}

TEST_CASE("config: shipped scenarios load with the documented sizes") {
  struct Row { const char* file; int sats; int stations; double sim; Mode mode; };
  const Row rows[] = {
      {"configs/S_direct.json", 144, 20, 10.0, Mode::Direct},
      {"configs/S_memory.json", 144, 20, 10.0, Mode::Memory},
      {"configs/M_direct.json", 528, 60, 60.0, Mode::Direct},
      {"configs/M_memory.json", 528, 60, 60.0, Mode::Memory},
      {"configs/L_direct.json", 1584, 120, 60.0, Mode::Direct},
      {"configs/L_memory.json", 1584, 120, 60.0, Mode::Memory},
  };
  for (const Row& row : rows) {
    CAPTURE(row.file);
    const Config c = load_config(source_path(row.file));
    CHECK(c.num_satellites() == row.sats);
    CHECK(c.num_stations() == row.stations);
    CHECK(c.sim_time_s == row.sim);
    CHECK(c.mode == row.mode);
    CHECK(c.name == std::filesystem::path(row.file).stem().string());
  }
}

TEST_CASE("config: hash ignores formatting and spelled-out defaults, and sees real changes") {
  const Config a = config_from_json(json::parse(R"({"name":"t","sim_time_s":5})"));
  const Config b = config_from_json(
      json::parse(R"({ "sim_time_s": 5.0, "name": "t", "source": {"f0": 0.98} })"));
  CHECK(config_hash(a) == config_hash(b));
  CHECK(config_hash(a).size() == 16);

  Config c = a;
  c.sim_time_s = 6;  // what --sim-time does
  CHECK(config_hash(c) != config_hash(a));
  Config d = a;
  d.source.rate_hz *= 2;
  CHECK(config_hash(d) != config_hash(a));

  // The canonical form round-trips.
  CHECK(config_hash(config_from_json(to_json(a))) == config_hash(a));
}

TEST_CASE("config: FNV-1a reference values") {
  CHECK(fnv1a64("") == 0xcbf29ce484222325ull);
  CHECK(fnv1a64("a") == 0xaf63dc4c8601ec8cull);
  CHECK(fnv1a64("foobar") == 0x85944171f73967e8ull);
}

TEST_CASE("config: unknown keys, wrong types and out-of-range values are errors") {
  CHECK_THROWS_AS(config_from_json(json::parse(R"({"sim_tim_s": 5})")), ConfigError);
  CHECK_THROWS_AS(config_from_json(json::parse(R"({"source": {"rate": 1e9}})")), ConfigError);
  CHECK_THROWS_AS(config_from_json(json::parse(R"({"sim_time_s": "5"})")), ConfigError);
  CHECK_THROWS_AS(config_from_json(json::parse(R"({"mode": "both"})")), ConfigError);
  CHECK_THROWS_AS(config_from_json(json::parse(R"({"sim_time_s": -1})")), ConfigError);
  CHECK_THROWS_AS(config_from_json(json::parse(R"({"source": {"f0": 1.5}})")), ConfigError);
  CHECK_THROWS_AS(config_from_json(json::parse(R"({"station": {"memories": 0}})")), ConfigError);
  CHECK_THROWS_AS(config_from_json(json::parse(R"({"constellation": {"planes": 2.5}})")),
                  ConfigError);
  CHECK_THROWS_AS(load_config("/nonexistent/config.json"), ConfigError);
}

TEST_CASE("config: contact sampling fits the integer nanosecond representation") {
  CHECK_THROWS_AS(config_from_json(json{{"sim_time_s", 1e-12}}), ConfigError);
  CHECK_THROWS_AS(config_from_json(json{{"contact", {{"step_s", 1e-12}}}}), ConfigError);
  CHECK_THROWS_AS(config_from_json(json{{"contact", {{"step_s", 1e20}}}}), ConfigError);
  CHECK_THROWS_AS(config_from_json(json{{"contact", {{"step_s", 1e-9}}}}), ConfigError);
  CHECK_THROWS_AS(config_from_json(json{{"ground", {{"stations_per_region", 1'000'000'000}}}}),
                  ConfigError);
  CHECK_NOTHROW(config_from_json(json{{"sim_time_s", 1e-9}, {"contact", {{"step_s", 1e-9}}}}));
}

TEST_CASE("cli: defaults depend on the engine") {
  const Options s = parse({"--config", "c.json"});
  CHECK(s.engine == EngineKind::Serial);
  CHECK(s.store == StoreKind::Serial);
  CHECK(s.sched == SchedKind::None);
  CHECK(s.obs == ObsMode::Deferred);
  CHECK(s.threads == 1);
  CHECK(s.seed == 1);

  const Options p = parse({"--config", "c.json", "--engine", "parallel", "--threads=8",
                           "--seed", "9", "--obs", "naive", "--sim-time", "2.5"});
  CHECK(p.engine == EngineKind::Parallel);
  CHECK(p.store == StoreKind::OrderFree);
  CHECK(p.sched == SchedKind::Dynamic);
  CHECK(p.obs == ObsMode::Naive);
  CHECK(p.threads == 8);
  CHECK(p.seed == 9);
  CHECK(*p.sim_time_s == 2.5);
}

TEST_CASE("cli: the P0 acceptance command line is accepted") {
  const Options o = parse({"--config", "configs/S_direct.json", "--engine", "serial", "--store",
                           "serial", "--threads", "1", "--seed", "1", "--out", "/tmp/x.jsonl"});
  CHECK(o.out == "/tmp/x.jsonl");
}

TEST_CASE("cli: invalid combinations are rejected") {
  // serial engine requires store serial, one thread, no scheduler
  CHECK_THROWS_AS(parse({"--config", "c", "--engine", "serial", "--store", "orderfree"}), CliError);
  CHECK_THROWS_AS(parse({"--config", "c", "--engine", "serial", "--threads", "2"}), CliError);
  CHECK_THROWS_AS(parse({"--config", "c", "--engine", "serial", "--sched", "dynamic"}), CliError);
  // parallel engine forbids store serial
  CHECK_THROWS_AS(parse({"--config", "c", "--engine", "parallel", "--store", "serial"}), CliError);
  // static-oracle needs the pilot run's loads
  CHECK_THROWS_AS(parse({"--config", "c", "--engine", "parallel", "--sched", "static-oracle"}),
                  CliError);
  // malformed input
  CHECK_THROWS_AS(parse({}), CliError);
  CHECK_THROWS_AS(parse({"--config"}), CliError);
  CHECK_THROWS_AS(parse({"--config", "c", "--engine", "fast"}), CliError);
  CHECK_THROWS_AS(parse({"--config", "c", "--threads", "0"}), CliError);
  CHECK_THROWS_AS(parse({"--config", "c", "--seed", "-3"}), CliError);
  CHECK_THROWS_AS(parse({"--config", "c", "--sim-time", "0"}), CliError);
  CHECK_THROWS_AS(parse({"--config", "c", "--bogus"}), CliError);
}

TEST_CASE("cli: every store and scheduler name parses") {
  for (const char* s : {"orderfree", "central", "sharded", "globallock"}) {
    const Options o = parse({"--config", "c", "--engine", "parallel", "--store", s});
    CHECK(std::string(to_string(o.store)) == s);
  }
  for (const char* s : {"static-geo", "static-sa", "dynamic", "dynamic-claim"}) {
    const Options o = parse({"--config", "c", "--engine", "parallel", "--sched", s, "--oracle-load", "loads.csv"});
    CHECK(std::string(to_string(o.sched)) == s);
  }
  const Options o = parse({"--config", "c", "--engine", "parallel", "--sched", "static-oracle",
                           "--oracle-load", "loads.csv"});
  CHECK(o.sched == SchedKind::StaticOracle);
}

TEST_CASE("result: one appended line per run, with every field AGENTS.md lists") {
  const Options opt = parse({"--config", "configs/S_direct.json", "--seed", "5"});
  const Config cfg = load_config(source_path("configs/S_direct.json"));
  RunResult r = make_run_result(opt, cfg);
  const json j = to_json(r);
  for (const char* key :
       {"schema", "git_hash", "git_dirty", "config_name", "config_hash", "engine", "store",
        "sched", "obs", "threads", "seed", "sim_time_s", "wall_s", "events", "windows",
        "phase_s", "metrics", "hostname", "compiler", "compiler_flags", "timestamp"}) {
    CAPTURE(key);
    CHECK(j.contains(key));
  }
  for (const char* key : {"event", "lock", "barrier", "drain", "observe", "sched"}) {
    CAPTURE(key);
    CHECK(j["phase_s"].contains(key));
  }
  CHECK(j["config_name"] == "S_direct");
  CHECK(j["seed"] == 5);
  CHECK(j["events"] == 0);
  CHECK(j["engine"] == "serial");
  CHECK(j["sched"] == "none");
  CHECK(!j["hostname"].get<std::string>().empty());

  const auto path = std::filesystem::temp_directory_path() /
                    ("nosig_test_" + std::to_string(::getpid()) + "/sub/out.jsonl");
  std::filesystem::remove_all(path.parent_path().parent_path());
  append_jsonl(path.string(), j);  // creates parent directories
  append_jsonl(path.string(), j);  // appends, never truncates
  std::ifstream in(path);
  std::string line;
  int lines = 0;
  while (std::getline(in, line)) {
    ++lines;
    CHECK(json::parse(line)["config_hash"] == j["config_hash"]);
  }
  CHECK(lines == 2);
  std::filesystem::remove_all(path.parent_path().parent_path());
}

TEST_CASE("config: sticky slack is finite, nonnegative, canonical and part of the hash") {
  const auto defaults = config_from_json(json::object());
  CHECK(defaults.engine.sticky_slack == .02);
  auto spelled = config_from_json(json{{"engine", {{"sticky_slack", .02}}}});
  CHECK(config_hash(defaults) == config_hash(spelled));
  for (double slack : {0., .2}) {
    const auto c = config_from_json(json{{"engine", {{"sticky_slack", slack}}}});
    CHECK(c.engine.sticky_slack == slack);
    CHECK(to_json(c)["engine"]["sticky_slack"] == slack);
    CHECK(config_hash(c) != config_hash(defaults));
    CHECK(config_hash(config_from_json(to_json(c))) == config_hash(c));
  }
  CHECK_THROWS_AS(config_from_json(json{{"engine", {{"sticky_slack", -.01}}}}), ConfigError);
  CHECK_THROWS_AS(config_from_json(json{{"engine", {{"sticky_slack", "0.05"}}}}), ConfigError);
  for (double invalid : {std::numeric_limits<double>::infinity(), std::numeric_limits<double>::quiet_NaN()}) {
    auto c = defaults; c.engine.sticky_slack = invalid; CHECK_THROWS_AS(validate(c), ConfigError);
  }
}
