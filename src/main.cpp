// nosig: order-free parallel simulation of satellite quantum networks.
#include <cstdio>
#include <chrono>
#include <exception>

#include "core/config.hpp"
#include "core/options.hpp"
#include "core/result.hpp"
#include "engine/run.hpp"

int main(int argc, char** argv) {
  using namespace nosig;
  try {
    const Options opt = parse_cli(argc, argv);
    if (opt.help) {
      std::fputs(usage().c_str(), stdout);
      return 0;
    }
    const auto config_start = std::chrono::steady_clock::now();
    Config cfg = load_config(opt.config_path);
    if (opt.sim_time_s) {
      cfg.sim_time_s = *opt.sim_time_s;
      validate(cfg);
    }

    const double config_s = std::chrono::duration<double>(std::chrono::steady_clock::now() - config_start).count();
    RunResult result = run_simulation(opt, cfg);
    result.setup_s += config_s;
    append_jsonl(opt.out, to_json(result));
    return 0;
  } catch (const CliError& e) {
    std::fprintf(stderr, "nosig: %s\n\n%s", e.what(), usage().c_str());
    return 2;
  } catch (const std::exception& e) {
    std::fprintf(stderr, "nosig: %s\n", e.what());
    return 1;
  }
}
