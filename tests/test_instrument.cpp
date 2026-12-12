#include <doctest/doctest.h>
#include <array>
#include "core/instrument.hpp"
using namespace nosig;
TEST_CASE("wait sampling randomizes positions within each block and separates worker streams") {
  WaitSample a(1), b(2);
  std::array<unsigned,64> positions{};
  unsigned coincident=0;
  for (int i=0;i<6400;++i) {
    const auto before_a=a.samples, before_b=b.samples;
    const auto ta=a.begin(), tb=b.begin();
    if (a.samples!=before_a) ++positions[i%64];
    if (a.samples!=before_a && b.samples!=before_b) ++coincident;
    a.end(ta); b.end(tb);
  }
#ifndef NOSIG_NO_INSTR
  CHECK(a.calls==6400); CHECK(a.samples==100); CHECK(b.samples==100);
  unsigned occupied=0; for (auto n:positions) occupied+=n!=0;
  CHECK(occupied>32); CHECK(coincident<10);
  CHECK(a.seconds>0); CHECK(b.seconds>0);
#else
  CHECK(a.calls==0); CHECK(a.samples==0); CHECK(a.seconds==0);
#endif
}
