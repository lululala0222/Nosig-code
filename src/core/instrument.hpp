#pragma once
#include <chrono>
#include <cstdint>
#include <atomic>
namespace nosig {
#ifdef NOSIG_NO_INSTR
struct PhaseClock {
  using time_point = int;
  static int now() { return 0; }
};
inline double elapsed(int, int) { return 0; }
#else
using PhaseClock = std::chrono::steady_clock;
inline double elapsed(PhaseClock::time_point a, PhaseClock::time_point b) {
  return std::chrono::duration<double>(b-a).count();
}
#endif
struct WaitSample {
  std::uint64_t calls = 0;
  std::uint64_t samples = 0;
  double seconds = 0;
  // A separate instrumentation stream per sampler (and thus per worker). Construction
  // order assigns stream ids; neither construction nor sampling touches model RNGs.
  WaitSample() : WaitSample(next_stream()) {}
  explicit WaitSample(std::uint64_t stream) : random_(mix(stream)) {}
  PhaseClock::time_point begin() {
#ifndef NOSIG_NO_INSTR
    const auto slot = calls++ & 63;
    if (slot == 0) {
      random_ ^= random_ >> 12;
      random_ ^= random_ << 25;
      random_ ^= random_ >> 27;
      position_ = (random_ * 2685821657736338717ull) >> 58;
    }
    sampled_ = slot == position_;
    if (sampled_) { ++samples; return PhaseClock::now(); }
#endif
    return {};
  }
  void end(PhaseClock::time_point t) {
#ifndef NOSIG_NO_INSTR
    if (sampled_) seconds += 64 * elapsed(t, PhaseClock::now());
#else
    (void)t;
#endif
  }
 private:
  static std::uint64_t next_stream() {
#ifndef NOSIG_NO_INSTR
    static std::atomic<std::uint64_t> stream{0};
    return stream.fetch_add(1, std::memory_order_relaxed);
#else
    return 0;
#endif
  }
  static std::uint64_t mix(std::uint64_t x) {
    x += 0x9e3779b97f4a7c15ull;
    x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ull;
    x = (x ^ (x >> 27)) * 0x94d049bb133111ebull;
    return (x ^ (x >> 31)) | 1;
  }
  std::uint64_t random_, position_ = 0;
  bool sampled_ = false;
};
} // namespace nosig
