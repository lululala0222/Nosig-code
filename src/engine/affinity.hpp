#pragma once
#include <vector>
#include <sched.h>

namespace nosig {
// First available logical CPU of each physical (socket, core), in topology order.
std::vector<int> physical_cpus();
void pin_current_thread(int cpu);

// Worker zero runs on the caller. Restore its affinity on return, including exceptions.
class AffinityGuard {
 public:
  explicit AffinityGuard(bool enabled);
  ~AffinityGuard();
  AffinityGuard(const AffinityGuard&) = delete;
  AffinityGuard& operator=(const AffinityGuard&) = delete;
 private:
  bool enabled_;
  cpu_set_t saved_{};
};
}  // namespace nosig
