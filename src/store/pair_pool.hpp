// Stable-address slabs; growth is amortized, and the free list serves steady-state pairs.
#pragma once
#include <cassert>
#include <memory>
#include <vector>
#include "store/pair_state.hpp"
namespace nosig {
class PairPool {
 public:
  explicit PairPool(std::size_t slab_size = 4096) : slab_size_(slab_size) { assert(slab_size > 0); grow(); }
  PairState* allocate() {
    if (!free_) grow();
    PairState* p = free_;
    free_ = p->next_free;
    *p = PairState{}; // includes forwarding, endpoint records, frame and parents
    ++live_;
    return p;
  }
  void release(PairState* p) {
    assert(live_ > 0);
    p->next_free = free_;
    free_ = p;
    --live_;
  }
  std::uint64_t live() const { return live_; }

  // Moving free states between pools (the order-free store's per-worker pools and its
  // shared depot). These do not change `live_`: a state released into a pool other than the
  // one it was allocated from is accounted for by the caller.
  bool has_free() const { return free_ != nullptr; }
  PairState* take_free() {
    PairState* p = free_;
    if (p) free_ = p->next_free;
    return p;
  }
  void give_free(PairState* p) {
    p->next_free = free_;
    free_ = p;
  }
  // Splices a whole chain (head ... tail, linked by next_free) in front of the free list
  // without touching the states in between.
  void give_free_chain(PairState* head, PairState* tail) {
    tail->next_free = free_;
    free_ = head;
  }
  // Allocation and release without the live counter (callers that count per worker).
  PairState* allocate_uncounted() {
    if (!free_) grow();
    PairState* p = free_;
    free_ = p->next_free;
    *p = PairState{};
    return p;
  }
 private:
  void grow() {
    auto slab = std::make_unique<PairState[]>(slab_size_);
    for (std::size_t i = 0; i < slab_size_; ++i) {
      slab[i].next_free = free_;
      free_ = &slab[i];
    }
    slabs_.push_back(std::move(slab));
  }
  std::size_t slab_size_;
  std::vector<std::unique_ptr<PairState[]>> slabs_;
  PairState* free_ = nullptr;
  std::uint64_t live_ = 0;
};
} // namespace nosig
