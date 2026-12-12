// Binary min-heap of events ordered by (time, src, seq). Also orders radix timestamp ties
// and supplies the test-only legacy queue. Storage is a reused vector: pushing
// allocates only when the heap grows beyond its previous maximum.
#pragma once

#include <cstddef>
#include <vector>

#include "engine/event.hpp"
#include "core/perf_profile.hpp"

namespace nosig {

class EventHeap {
 public:
  bool empty() const { return v_.empty(); }
  std::size_t size() const { return v_.size(); }
  const Event& top() const { return v_.front(); }
  // Time of the earliest event, or kTimeNever.
  sim_time_t min_time() const { NOSIG_PERF_SCOPE(QueuePeek); return v_.empty() ? kTimeNever : v_.front().time; }
  void reserve(std::size_t n) { v_.reserve(n); }

  void push(const Event& e) {
    NOSIG_PERF_SCOPE(QueuePush);
    std::size_t i = v_.size();
    v_.push_back(e);
    while (i > 0) {
      const std::size_t parent = (i - 1) / 2;
      if (!event_before(e, v_[parent])) break;
      v_[i] = v_[parent];
      i = parent;
    }
    v_[i] = e;
  }

  Event pop() {
    NOSIG_PERF_SCOPE(QueuePop);
    const Event result = v_.front();
    const Event last = v_.back();
    v_.pop_back();
    const std::size_t n = v_.size();
    if (n > 0) {
      std::size_t i = 0;
      for (;;) {
        std::size_t child = 2 * i + 1;
        if (child >= n) break;
        if (child + 1 < n && event_before(v_[child + 1], v_[child])) ++child;
        if (!event_before(v_[child], last)) break;
        v_[i] = v_[child];
        i = child;
      }
      v_[i] = last;
    }
    return result;
  }

 private:
  std::vector<Event> v_;
};

}  // namespace nosig
