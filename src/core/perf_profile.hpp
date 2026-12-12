#pragma once
// Development diagnostics only: enable with -DNOSIG_PERF_PROFILE in CMAKE_CXX_FLAGS.
// Inclusive sampled spans may nest and must not be summed as disjoint phases.
#ifdef NOSIG_PERF_PROFILE
#include <array>
#include <nlohmann/json.hpp>
#include "core/instrument.hpp"
namespace nosig {
enum class PerfPart { QueuePush, QueuePop, QueuePeek, RadixPush, RadixPop, RadixPeek, Outbox, Allocate, Release,
                      Lock, LockLive, LocalOp, Merge, Create, Apply, Bsm,
                      Claim, IdleVisit, ActiveVisit, MinScan, Count };
struct PerfCounters {
  std::array<WaitSample, static_cast<int>(PerfPart::Count)> spans;
  nlohmann::json json() const {
    nlohmann::json j;
    constexpr const char* names[] = {"queue_push", "queue_pop", "queue_peek", "radix_push", "radix_pop", "radix_peek", "outbox",
        "allocate", "release", "lock", "lock_live", "local_op", "merge", "create", "apply", "bsm",
        "claim", "idle_visit", "active_visit", "minimum_scan"};
    for (std::size_t i=0; i<spans.size(); ++i)
      j[names[i]] = {{"calls",spans[i].calls},{"samples",spans[i].samples},{"inclusive_s",spans[i].seconds}};
    return j;
  }
};
inline thread_local PerfCounters perf_counters;
class PerfScope {
 public:
  explicit PerfScope(PerfPart part) : sample_(perf_counters.spans[static_cast<int>(part)]), start_(sample_.begin()) {}
  ~PerfScope() { sample_.end(start_); }
 private:
  WaitSample& sample_;
  PhaseClock::time_point start_;
};
} // namespace nosig
#define NOSIG_PERF_SCOPE(part) ::nosig::PerfScope perf_scope_##part(::nosig::PerfPart::part)
#else
#define NOSIG_PERF_SCOPE(part) ((void)0)
#endif
