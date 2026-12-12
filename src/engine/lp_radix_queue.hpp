#pragma once
#include <algorithm>
#include <array>
#include <bit>
#include <stdexcept>
#include "engine/heap.hpp"

namespace nosig {
// Per-LP monotone radix queue. Peeking never commits the next timestamp: another LP
// may send an earlier event before the next window. Only pop() advances last_.
// Keys are nonnegative and >= the last popped time; equal-time ties use (src,seq).
class LpRadixQueue {
 public:
  bool empty() const { return size_ == 0; }
  std::size_t size() const { return size_; }
  sim_time_t min_time() const { NOSIG_PERF_SCOPE(RadixPeek); return minimum_; }
  void reserve(std::size_t n) { equal_.reserve(std::min<std::size_t>(n,8)); }
  void push(const Event& e) {
    NOSIG_PERF_SCOPE(RadixPush);
    if (e.time < last_) throw std::invalid_argument("LP radix queue requires nonnegative monotone timestamps");
    const auto bucket = std::bit_width(static_cast<std::uint64_t>(e.time ^ last_));
    if (bucket == 0) equal_.push(e);
    else { buckets_[bucket].push_back(e); occupied_ |= std::uint64_t{1} << bucket; }
    minimum_ = std::min(minimum_, e.time);
    ++size_;
  }
  Event pop() {
    NOSIG_PERF_SCOPE(RadixPop);
    if (equal_.empty()) {
      const auto bucket = std::countr_zero(occupied_);
      auto& values = buckets_[bucket];
      last_ = minimum_;
      occupied_ &= ~(std::uint64_t{1} << bucket);
      for (const auto& e : values) {
        const auto target = std::bit_width(static_cast<std::uint64_t>(e.time ^ last_));
        if (target == 0) equal_.push(e);
        else { buckets_[target].push_back(e); occupied_ |= std::uint64_t{1} << target; }
      }
      values.clear();
    }
    const auto result = equal_.pop();
    --size_;
    minimum_ = kTimeNever;
    if (!equal_.empty()) minimum_ = last_;
    else if (occupied_) {
      for (const auto& e : buckets_[std::countr_zero(occupied_)])
        minimum_ = std::min(minimum_,e.time);
    }
    return result;
  }
 private:
  sim_time_t last_ = 0, minimum_ = kTimeNever;
  std::size_t size_ = 0;
  // Bit 0 is unused; nonnegative int64 keys need buckets 0..63 only.
  std::uint64_t occupied_ = 0;
  std::array<std::vector<Event>,64> buckets_;
  EventHeap equal_;
};
} // namespace nosig
