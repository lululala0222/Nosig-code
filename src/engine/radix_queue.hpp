#pragma once
#include <algorithm>
#include <array>
#include <bit>
#include <cassert>
#include <stdexcept>
#include <vector>
#include "engine/heap.hpp"
namespace nosig {
// A monotone radix priority queue on nanosecond timestamps. Buckets are an internal
// queue representation, not simulation windows: every pop still returns the globally
// earliest (time,src,seq) event. A small heap orders events with the current timestamp.
// Keys must be nonnegative and not precede the last timestamp selected by a nonempty
// min_time() or pop(). Violations throw in every build before changing queue state.
class RadixEventQueue {
 public:
  void push(const Event& e) {
    NOSIG_PERF_SCOPE(RadixPush);
    if (e.time < last_) throw std::invalid_argument("radix queue requires nonnegative monotone timestamps");
    const auto bucket=std::bit_width(static_cast<std::uint64_t>(e.time^last_));
    if (!bucket) equal_.push(e); else buckets_[bucket].push_back(e);
    ++size_;
  }
  bool empty() const { return size_==0; }
  sim_time_t min_time() {
    NOSIG_PERF_SCOPE(RadixPeek);
    prepare(); return empty() ? kTimeNever : last_;
  }
  Event pop() { NOSIG_PERF_SCOPE(RadixPop); prepare(); --size_; return equal_.pop(); }
 private:
  void prepare() {
    if (!equal_.empty() || !size_) return;
    std::size_t bucket=1;
    while (buckets_[bucket].empty()) ++bucket;
    auto& events=buckets_[bucket];
    last_=kTimeNever;
    for (const auto& e:events) last_=std::min(last_,e.time);
    for (const auto& e:events) {
      const auto target=std::bit_width(static_cast<std::uint64_t>(e.time^last_));
      assert(target<bucket);
      if (!target) equal_.push(e); else buckets_[target].push_back(e);
    }
    events.clear();
  }
  sim_time_t last_=0;
  std::size_t size_=0;
  std::array<std::vector<Event>,65> buckets_;
  EventHeap equal_;
};
} // namespace nosig
