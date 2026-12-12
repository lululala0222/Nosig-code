// Small synchronization primitives shared by the stores and the parallel engine.
#pragma once

#include <atomic>
#include <thread>

#if defined(__x86_64__) || defined(__i386__)
#include <immintrin.h>
#endif

namespace nosig {

inline void cpu_relax() noexcept {
#if defined(__x86_64__) || defined(__i386__)
  _mm_pause();
#else
  std::this_thread::yield();
#endif
}

// Test-and-test-and-set spinlock with exponential backoff. Copying yields an UNLOCKED lock
// and assignment leaves the target's lock alone, so structs that embed one stay assignable
// (the pair pool resets a state with `*p = PairState{}` while nobody else can see it).
class SpinLock {
 public:
  SpinLock() noexcept = default;
  SpinLock(const SpinLock&) noexcept {}
  SpinLock& operator=(const SpinLock&) noexcept { return *this; }

  void lock() noexcept {
    int backoff = 1;
    for (;;) {
      if (!flag_.exchange(true, std::memory_order_acquire)) return;
      while (flag_.load(std::memory_order_relaxed)) {
        for (int i = 0; i < backoff; ++i) cpu_relax();
        if (backoff < 256) {
          backoff <<= 1;
        } else {
          std::this_thread::yield();  // the holder may have been descheduled
        }
      }
    }
  }
  bool try_lock() noexcept {
    return !flag_.load(std::memory_order_relaxed) && !flag_.exchange(true, std::memory_order_acquire);
  }
  void unlock() noexcept { flag_.store(false, std::memory_order_release); }

 private:
  std::atomic<bool> flag_{false};
};

// std::atomic<T> that can be copied and assigned like a plain T (loads and stores).
// Reads are acquire, writes are release: a reader that sees a published pointer also sees
// everything the writer stored before publishing it.
template <class T>
class CopyableAtomic {
 public:
  CopyableAtomic() noexcept = default;
  CopyableAtomic(T v) noexcept : v_(v) {}  // NOLINT: implicit on purpose
  CopyableAtomic(const CopyableAtomic& o) noexcept : v_(o.load()) {}
  CopyableAtomic& operator=(const CopyableAtomic& o) noexcept {
    store(o.load());
    return *this;
  }
  CopyableAtomic& operator=(T v) noexcept {
    store(v);
    return *this;
  }
  operator T() const noexcept { return load(); }  // NOLINT: implicit on purpose
  T operator->() const noexcept { return load(); }
  T load() const noexcept { return v_.load(std::memory_order_acquire); }
  void store(T v) noexcept { v_.store(v, std::memory_order_release); }

 private:
  std::atomic<T> v_{};
};

}  // namespace nosig
