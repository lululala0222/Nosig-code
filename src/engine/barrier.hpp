// Barrier for the two synchronization points of a round (the skeleton of Wu et al. 2020 and
// Unison; no novelty claimed). All `n` workers call wait(); the last one to arrive runs a
// serial section while the others are still blocked, then releases them. Waiters spin for
// `spin_iters` iterations and then sleep on a futex.
//
// The barrier is generation-based: `phase_` counts completed barriers, and its low bit is
// the "sense" of a classic sense-reversing barrier.
#pragma once

#include <atomic>
#include <climits>
#include <cstdint>

#include <linux/futex.h>
#include <sys/syscall.h>
#include <unistd.h>

#include "core/spinlock.hpp"

namespace nosig {

class Barrier {
 public:
  Barrier(int n, int spin_iters) : n_(static_cast<std::uint32_t>(n)), spin_(spin_iters) {}
  Barrier(const Barrier&) = delete;
  Barrier& operator=(const Barrier&) = delete;

  // Returns after all n workers have arrived and `serial()` has run exactly once, in the
  // last worker to arrive. Everything written by any worker before its wait() is visible to
  // `serial`, and everything `serial` writes is visible to every worker after wait().
  template <class F>
  void wait(F&& serial) {
    const std::uint32_t phase = phase_.load(std::memory_order_acquire);
    if (arrived_.fetch_add(1, std::memory_order_acq_rel) + 1 == n_) {
      serial();
      arrived_.store(0, std::memory_order_relaxed);
      phase_.store(phase + 1, std::memory_order_seq_cst);
      if (sleepers_.load(std::memory_order_seq_cst) != 0) {
        syscall(SYS_futex, futex_word(), FUTEX_WAKE_PRIVATE, INT_MAX, nullptr, nullptr, 0);
      }
      return;
    }
    for (int i = 0; i < spin_; ++i) {
      if (phase_.load(std::memory_order_acquire) != phase) return;
      cpu_relax();
    }
    sleepers_.fetch_add(1, std::memory_order_seq_cst);
    while (phase_.load(std::memory_order_seq_cst) == phase) {
      // Sleeps only if the word still equals `phase`; a wake-up between the check above and
      // this call makes it return immediately.
      syscall(SYS_futex, futex_word(), FUTEX_WAIT_PRIVATE, phase, nullptr, nullptr, 0);
    }
    sleepers_.fetch_sub(1, std::memory_order_seq_cst);
  }

  void wait() {
    wait([] {});
  }

 private:
  std::uint32_t* futex_word() { return reinterpret_cast<std::uint32_t*>(&phase_); }

  const std::uint32_t n_;
  const int spin_;
  alignas(64) std::atomic<std::uint32_t> phase_{0};
  alignas(64) std::atomic<std::uint32_t> arrived_{0};
  alignas(64) std::atomic<std::uint32_t> sleepers_{0};
};
static_assert(sizeof(std::atomic<std::uint32_t>) == sizeof(std::uint32_t));

}  // namespace nosig
