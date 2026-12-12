#include <doctest/doctest.h>
#include <atomic>
#include <thread>
#include <vector>
#include "engine/barrier.hpp"

using namespace nosig;
TEST_CASE("barrier: publication and exactly one serial section with futex and oversubscription") {
  for (int n : {1, 2, 8, 16}) for (int spin : {0, 64}) {
    constexpr int rounds = 500;
    Barrier barrier(n, spin);
    std::vector<int> values(n, -1);
    std::atomic<int> failures{0};
    int sections = 0, published = -1;
    std::vector<std::thread> threads;
    for (int w = 0; w < n; ++w) threads.emplace_back([&, w] {
      for (int r = 0; r < rounds; ++r) {
        values[w] = r;
        barrier.wait([&] {
          for (auto v : values) if (v != r) ++failures;
          ++sections;
          published = r;
        });
        if (published != r) ++failures;
        barrier.wait(); // protect the reads from the next round's writes
      }
    });
    for (auto& thread : threads) thread.join();
    INFO("threads=" << n << " spin=" << spin);
    CHECK(failures.load() == 0);
    CHECK(sections == rounds);
  }
}
