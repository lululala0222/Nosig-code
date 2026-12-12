#include <doctest/doctest.h>
#include "model/memory_index.hpp"
#include "core/rng.hpp"
using namespace nosig;
TEST_CASE("memory index exactly matches linear admission, swap and uid rules on random sequences") {
  for (const unsigned capacity : {1u,2u,16u,64u,65u,256u,4096u,16384u}) {
    MemoryIndex index(capacity);
    struct Ref { bool busy = false; sim_time_t time = 0; lp_id_t partner = 0; std::uint64_t uid = 0; };
    std::vector<Ref> slots(capacity);
    Rng rng(4321,capacity);
    sim_time_t now = 0;
    for (std::uint64_t step = 0; step < 20000; ++step) {
      const auto action = rng.below(4);
      if (action < 2) {
        unsigned n = 0;
        while (n < capacity && slots[n].busy) ++n;
        CHECK(index.lowest_free() == (n == capacity ? MemoryIndex::none : n));
        if (n != capacity) {
          const auto advance = rng.below(2); now += advance; // frequent equal-time ties
          const auto partner = static_cast<lp_id_t>(rng.below(7));
          slots[n] = {true,now,partner,step}; index.insert(n,step,partner,now);
        }
      } else {
        const auto n = rng.below(capacity);
        if (slots[n].busy) { index.erase(n); slots[n].busy = false; }
      }
      const auto excluded = static_cast<lp_id_t>(rng.below(7));
      auto old = MemoryIndex::none;
      for (unsigned n = 0; n < capacity; ++n) {
        if (!slots[n].busy || slots[n].partner == excluded) continue;
        if (old == MemoryIndex::none || slots[n].time < slots[old].time) old = n;
      }
      CHECK(index.oldest_different(excluded) == old);
      const auto uid = rng.below(step+1);
      auto match = MemoryIndex::none;
      for (unsigned n = 0; n < capacity; ++n)
        if (slots[n].busy && slots[n].uid == uid) { match = n; break; }
      CHECK(index.find(uid) == match);
    }
    for (unsigned n = 0; n < capacity; ++n) if (slots[n].busy) index.erase(n);
    CHECK(index.lowest_free() == 0);
    CHECK(index.oldest_different(0) == MemoryIndex::none);
  }
}
TEST_CASE("memory index preserves time ties when a lower slot is reused at the same timestamp") {
  MemoryIndex index(4);
  index.insert(0,1,1,10); index.insert(1,2,2,10); index.insert(2,3,3,10);
  index.erase(0); index.insert(0,4,3,10);
  CHECK(index.oldest_different(2) == 0);
  CHECK(index.oldest_different(3) == 1);
}
TEST_CASE("memory index handles wide nonmonotonic nanosecond timestamps and full 16384 capacity") {
  constexpr unsigned capacity=16384;
  MemoryIndex index(capacity);
  struct Ref { sim_time_t time; lp_id_t partner; };
  std::vector<Ref> slots(capacity);
  Rng rng(111,77);
  for (unsigned i=0;i<capacity;++i) {
    // Mix the entire nonnegative sim_time_t domain, without monotonic arrival assumptions.
    const auto bits=rng.next();
    const auto time=static_cast<sim_time_t>(bits & INT64_MAX);
    const auto partner=static_cast<lp_id_t>(rng.below(17));
    REQUIRE(index.lowest_free()==i);
    index.insert(i,100000+i,partner,time); slots[i]={time,partner};
  }
  CHECK(index.lowest_free()==MemoryIndex::none);
  for (lp_id_t excluded=0;excluded<17;++excluded) {
    auto expected=MemoryIndex::none;
    for (unsigned i=0;i<capacity;++i) if (slots[i].partner!=excluded &&
        (expected==MemoryIndex::none || slots[i].time<slots[expected].time)) expected=i;
    CHECK(index.oldest_different(excluded)==expected);
  }
  // Drain in a full permutation, checking every uid, then refill and drain all slots again.
  for (unsigned i=0;i<capacity;++i) {
    const auto slot=(i*8191u)%capacity;
    CHECK(index.find(100000+slot)==slot);
    index.erase(slot); CHECK(index.find(100000+slot)==MemoryIndex::none);
  }
  CHECK(index.lowest_free()==0); CHECK(index.oldest_different(0)==MemoryIndex::none);
  for (unsigned i=0;i<capacity;++i) index.insert(i,i,1,INT64_MAX-i);
  CHECK(index.lowest_free()==MemoryIndex::none);
  CHECK(index.oldest_different(0)==capacity-1);
  for (unsigned i=0;i<capacity;++i) index.erase(i);
  CHECK(index.lowest_free()==0); CHECK(index.oldest_different(0)==MemoryIndex::none);
}
