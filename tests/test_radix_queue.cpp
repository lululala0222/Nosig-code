#include <doctest/doctest.h>
#include "engine/radix_queue.hpp"
#include "engine/lp_radix_queue.hpp"
#include "core/rng.hpp"
using namespace nosig;
TEST_CASE("serial radix queue preserves every global event key with ties and interleaved monotone pushes") {
  Rng rng(491,4); RadixEventQueue radix; EventHeap reference;
  std::uint64_t seq=0;
  const auto push=[&](sim_time_t now) {
    Event e{}; const auto dt=rng.below(1000000000000ull);
    e.time=now+static_cast<sim_time_t>(dt); e.seq=seq++;
    e.src=static_cast<lp_id_t>(rng.below(100));
    reference.push(e); radix.push(e);
    // Include ties at time zero, near INT64_MAX, and ties on both time and src.
    e.seq=seq++; reference.push(e);radix.push(e);
  };
  for (int i=0;i<1000;++i) push(0);
  for (int i=0;i<100000;++i) {
    const auto a=reference.pop(),b=radix.pop();
    REQUIRE(a.time==b.time); REQUIRE(a.src==b.src); REQUIRE(a.seq==b.seq);
    if (i%2==0) push(a.time);
  }
  while (!reference.empty()) {
    const auto a=reference.pop(),b=radix.pop();
    CHECK(a.time==b.time); CHECK(a.src==b.src); CHECK(a.seq==b.seq);
  }
  CHECK(radix.empty());
  Event e{}; e.time=INT64_MAX-1; radix.push(e);CHECK(radix.pop().time==e.time);
}
TEST_CASE("radix keys reject negative and regressing timestamps in Release too") {
  RadixEventQueue queue; Event e{};
  e.time=-1; CHECK_THROWS_AS(queue.push(e),std::invalid_argument); CHECK(queue.empty());
  e.time=9; queue.push(e); CHECK(queue.pop().time==9);
  e.time=8; CHECK_THROWS_AS(queue.push(e),std::invalid_argument); CHECK(queue.empty());
  e.time=9; queue.push(e); CHECK(queue.pop().time==9);
  e.time=11; queue.push(e); CHECK(queue.min_time()==11);
  e.time=10; CHECK_THROWS_AS(queue.push(e),std::invalid_argument);
  CHECK(queue.pop().time==11);CHECK(queue.empty());
  LpRadixQueue lp; e.time=-1; CHECK_THROWS_AS(lp.push(e),std::invalid_argument);
  e.time=9; lp.push(e); CHECK(lp.pop().time==9);
  e.time=8; CHECK_THROWS_AS(lp.push(e),std::invalid_argument); CHECK(lp.empty());
}
TEST_CASE("radix insertion at current minimum and every redistribution boundary") {
  RadixEventQueue queue; EventHeap reference;
  std::uint64_t seq=0;
  const auto push=[&](sim_time_t t) { Event e{};e.time=t;e.seq=seq++;queue.push(e);reference.push(e); };
  push(0); push(INT64_MAX-1); push(INT64_MAX);
  for (int bit=1;bit<63;++bit) {
    const auto boundary=sim_time_t{1}<<bit;
    push(boundary-1);push(boundary);push(boundary+1);
  }
  while (!reference.empty()) {
    const auto minimum=reference.min_time();
    CHECK(queue.min_time()==minimum);
    // Inserts a tied key after peek/redistribution, including near INT64_MAX.
    push(minimum);
    for (int i=0;i<2;++i) {
      const auto a=reference.pop(), b=queue.pop();
      CHECK(a.time==b.time); CHECK(a.seq==b.seq);
    }
  }
  CHECK(queue.empty());
}
TEST_CASE("LP radix peeks allow intervening arrivals and preserve interleaved event keys") {
  LpRadixQueue queue; EventHeap reference;Rng rng(701,8);
  Event e{};e.time=100;queue.push(e);reference.push(e);
  CHECK(queue.min_time()==100);
  e.time=10;queue.push(e);reference.push(e);
  CHECK(queue.pop().time==reference.pop().time);
  std::uint64_t seq=1;sim_time_t now=10;
  for (int i=0;i<100000;++i) {
    for (int k=0;k<2;++k) {
      Event next{}; const auto dt=rng.below(1000000000);
      next.time=now+static_cast<sim_time_t>(dt);next.seq=seq++;
      next.src=static_cast<lp_id_t>(rng.below(100));
      queue.push(next);reference.push(next);
    }
    CHECK(queue.min_time()==reference.min_time());
    const auto a=reference.pop(),b=queue.pop();now=a.time;
    REQUIRE(a.time==b.time);REQUIRE(a.src==b.src);REQUIRE(a.seq==b.seq);
  }
  e.time=INT64_MAX-1;queue.push(e);reference.push(e);
  while(!reference.empty()) {
    const auto a=reference.pop(),b=queue.pop();
    REQUIRE(a.time==b.time);REQUIRE(a.src==b.src);REQUIRE(a.seq==b.seq);
  }
  CHECK(queue.empty());
}
