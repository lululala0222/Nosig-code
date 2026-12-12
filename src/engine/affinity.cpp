#include "engine/affinity.hpp"

#include <cerrno>
#include <cstring>
#include <fstream>
#include <map>
#include <stdexcept>
#include <string>
#include <utility>

namespace nosig {
namespace {
std::runtime_error affinity_error() {
  return std::runtime_error(std::string("CPU affinity: ") + std::strerror(errno));
}
int read_int(const std::string& path) {
  std::ifstream f(path);
  int value;
  if (!(f >> value)) throw std::runtime_error("cannot read CPU topology: " + path);
  return value;
}
}  // namespace
std::vector<int> physical_cpus() {
  cpu_set_t allowed;
  if (sched_getaffinity(0, sizeof allowed, &allowed) != 0) throw affinity_error();
  std::map<std::pair<int, int>, int> cores;
  for (int cpu = 0; cpu < CPU_SETSIZE; ++cpu) {
    if (!CPU_ISSET(cpu, &allowed)) continue;
    const auto base = "/sys/devices/system/cpu/cpu" + std::to_string(cpu) + "/topology/";
    const auto socket = read_int(base + "physical_package_id");
    const auto core = read_int(base + "core_id");
    cores.try_emplace({socket, core}, cpu);
  }
  std::vector<int> cpus;
  for (const auto& [key, cpu] : cores) cpus.push_back(cpu);
  if (cpus.empty()) throw std::runtime_error("no available physical CPU cores");
  return cpus;
}
void pin_current_thread(int cpu) {
  if (cpu < 0 || cpu >= CPU_SETSIZE) throw std::runtime_error("CPU outside affinity mask range");
  cpu_set_t mask;
  CPU_ZERO(&mask);
  CPU_SET(cpu, &mask);
  if (sched_setaffinity(0, sizeof mask, &mask) != 0) throw affinity_error();
}
AffinityGuard::AffinityGuard(bool enabled) : enabled_(enabled) {
  if (enabled_ && sched_getaffinity(0, sizeof saved_, &saved_) != 0) throw affinity_error();
}
AffinityGuard::~AffinityGuard() {
  if (enabled_) sched_setaffinity(0, sizeof saved_, &saved_);
}
}  // namespace nosig
