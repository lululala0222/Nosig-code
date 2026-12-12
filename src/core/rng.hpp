// xoshiro256++ random stream. One stream per LP, seeded from (global seed, stream id).
//
// Rule (AGENTS.md): every random decision consumes a FIXED number of draws, whatever the
// state values. All helpers here consume exactly one draw. Do not add rejection loops, and do
// not use <random> distributions: their draw counts and results differ between standard
// libraries.
#pragma once

#include <cmath>
#include <cstdint>

namespace nosig {

class Rng {
 public:
  Rng() : Rng(0, 0) {}

  // Independent stream for (seed, stream). Streams of different LPs do not overlap in
  // practice: the 256-bit state is filled by SplitMix64 from a hash of both inputs.
  Rng(std::uint64_t seed, std::uint64_t stream) {
    std::uint64_t x = seed ^ (0x9E3779B97F4A7C15ull * (stream + 1));
    x = splitmix(x) ^ (stream * 0xD1B54A32D192ED03ull);
    for (auto& s : s_) s = splitmix(x);
    if ((s_[0] | s_[1] | s_[2] | s_[3]) == 0) s_[0] = 1;  // the all-zero state is absorbing
  }

  // One raw 64-bit draw.
  std::uint64_t next() {
    const std::uint64_t result = rotl(s_[0] + s_[3], 23) + s_[0];
    const std::uint64_t t = s_[1] << 17;
    s_[2] ^= s_[0];
    s_[3] ^= s_[1];
    s_[1] ^= s_[2];
    s_[0] ^= s_[3];
    s_[2] ^= t;
    s_[3] = rotl(s_[3], 45);
    ++draws_;
    return result;
  }

  // Uniform in [0, 1) with 53 random bits. One draw.
  double uniform() { return static_cast<double>(next() >> 11) * 0x1.0p-53; }

  // Uniform in (0, 1]. One draw. Safe as the argument of log().
  double uniform_pos() { return static_cast<double>((next() >> 11) + 1) * 0x1.0p-53; }

  // Exponential with the given rate (mean 1/rate). One draw.
  double exponential(double rate) { return -std::log(uniform_pos()) / rate; }

  // Integer in [0, n). One draw (multiply-shift; the bias is below n / 2^64).
  std::uint64_t below(std::uint64_t n) {
    return static_cast<std::uint64_t>((static_cast<u128>(next()) * n) >> 64);
  }

  // True with probability p. One draw, also when p is 0 or 1.
  bool bernoulli(double p) { return uniform() < p; }

  // Number of draws consumed so far (tests use it to check the fixed-draw rule).
  std::uint64_t draws() const { return draws_; }

 private:
  __extension__ typedef unsigned __int128 u128;  // GCC and Clang; not ISO C++
  static std::uint64_t rotl(std::uint64_t x, int k) { return (x << k) | (x >> (64 - k)); }
  static std::uint64_t splitmix(std::uint64_t& x) {
    std::uint64_t z = (x += 0x9E3779B97F4A7C15ull);
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBull;
    return z ^ (z >> 31);
  }

  std::uint64_t s_[4];
  std::uint64_t draws_ = 0;
};

// Stream ids that are not LP ids (LP ids are small dense integers).
namespace rng_stream {
inline constexpr std::uint64_t kGroundPlacement = 0xFFFF'FFFF'0000'0001ull;
inline constexpr std::uint64_t kStartEpoch = 0xFFFF'FFFF'0000'0002ull;
inline constexpr std::uint64_t kPlacementSA = 0xFFFF'FFFF'0000'0003ull;
}  // namespace rng_stream

}  // namespace nosig
