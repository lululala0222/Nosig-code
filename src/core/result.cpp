#include "core/result.hpp"

#include <cerrno>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <stdexcept>

#include <fcntl.h>
#include <unistd.h>

#include "core/build_info.hpp"

namespace nosig {

using nlohmann::json;

std::string hostname() {
  char buf[256] = {0};
  if (gethostname(buf, sizeof buf - 1) != 0) return "unknown";
  return buf;
}

namespace {

std::string utc_now() {
  const std::time_t t = std::time(nullptr);
  std::tm tm{};
  gmtime_r(&t, &tm);
  char buf[32];
  std::strftime(buf, sizeof buf, "%Y-%m-%dT%H:%M:%SZ", &tm);
  return buf;
}

}  // namespace

RunResult make_run_result(const Options& opt, const Config& cfg) {
  RunResult r;
  r.config_name = cfg.name;
  r.config_hash = config_hash(cfg);
  r.config_file = opt.config_path;
  r.mode = to_string(cfg.mode);
  r.engine = opt.engine;
  r.store = opt.store;
  r.sched = opt.sched;
  r.obs = opt.obs;
  r.threads = opt.threads;
  r.seed = opt.seed;
  r.sim_time_s = cfg.sim_time_s;
  return r;
}

json to_json(const RunResult& r) {
  return json{
      {"schema", kResultSchema},
      {"timestamp", utc_now()},
      {"git_hash", kGitHash},
      {"git_dirty", kGitDirty},
      {"hostname", hostname()},
      {"compiler", kCompiler},
      {"compiler_flags", kCompilerFlags},
      {"build_type", kBuildType},
      {"tsan", kTsan},
      {"config_name", r.config_name},
      {"config_hash", r.config_hash},
      {"config_file", r.config_file},
      {"mode", r.mode},
      {"engine", to_string(r.engine)},
      {"store", to_string(r.store)},
      {"sched", to_string(r.sched)},
      {"obs", to_string(r.obs)},
      {"threads", r.threads},
      {"pinned", r.pinned},
      {"seed", r.seed},
      {"sim_time_s", r.sim_time_s},
      {"wall_s", r.wall_s},
      {"setup_s", r.setup_s},
      {"events", r.events},
      {"windows", r.windows},
      {"lookahead_ns", r.lookahead_ns},
      {"phase_s",
       {{"event", r.phase.event},
        {"lock", r.phase.lock},
        {"barrier", r.phase.barrier},
        {"drain", r.phase.drain},
        {"observe", r.phase.observe},
        {"sched", r.phase.sched}}},
      {"metrics", r.metrics},
      {"extra", r.extra},
  };
}

void append_jsonl(const std::string& path, const json& line) {
  const std::string text = line.dump() + "\n";
  if (path.empty()) {
    std::fwrite(text.data(), 1, text.size(), stdout);
    std::fflush(stdout);
    return;
  }
  const std::filesystem::path p(path);
  if (p.has_parent_path()) {
    std::error_code ec;
    std::filesystem::create_directories(p.parent_path(), ec);
  }
  const int fd = ::open(path.c_str(), O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
  if (fd < 0) {
    throw std::runtime_error("cannot open " + path + " for appending: " + std::strerror(errno));
  }
  // One write() on an O_APPEND descriptor: the line lands at the end of the file in one piece.
  const char* data = text.data();
  std::size_t left = text.size();
  while (left > 0) {
    const ssize_t n = ::write(fd, data, left);
    if (n < 0) {
      if (errno == EINTR) continue;
      const std::string err = std::strerror(errno);
      ::close(fd);
      throw std::runtime_error("write to " + path + " failed: " + err);
    }
    data += n;
    left -= static_cast<std::size_t>(n);
  }
  ::close(fd);
}

}  // namespace nosig
