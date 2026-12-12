// The statistics helpers the other tests rely on must themselves be right, and the tests
// built on them must be able to fail.
#include <doctest/doctest.h>

#include <cmath>
#include <cstdint>
#include <vector>

#include "core/rng.hpp"
#include "stats.hpp"

using namespace teststats;

TEST_CASE("stats: chi-square survival function matches table values") {
  CHECK(chi2_sf(3.841458820694124, 1) == doctest::Approx(0.05).epsilon(1e-9));
  CHECK(chi2_sf(18.307038053275146, 10) == doctest::Approx(0.05).epsilon(1e-9));
  CHECK(chi2_sf(124.34211340400407, 100) == doctest::Approx(0.05).epsilon(1e-9));
  CHECK(chi2_sf(6.6348966010212145, 1) == doctest::Approx(0.01).epsilon(1e-9));
  CHECK(chi2_sf(0.0, 5) == 1.0);
  CHECK(chi2_sf(2.0, 2) == doctest::Approx(std::exp(-1.0)).epsilon(1e-12));
}

TEST_CASE("stats: the chi-square tests accept a fair sample and reject a biased one") {
  nosig::Rng rng(1, 0);
  const std::vector<double> prob = {0.1, 0.2, 0.3, 0.4};
  auto sample = [&](const std::vector<double>& p, int n) {
    std::vector<std::uint64_t> h(p.size(), 0);
    for (int i = 0; i < n; ++i) {
      const double u = rng.uniform();
      double cum = 0;
      std::size_t k = 0;
      for (; k + 1 < p.size(); ++k) {
        cum += p[k];
        if (u < cum) break;
      }
      ++h[k];
    }
    return h;
  };
  const auto fair1 = sample(prob, 100000);
  const auto fair2 = sample(prob, 100000);
  // A 1% shift of probability between two outcomes is detected at this sample size.
  const auto biased = sample({0.11, 0.19, 0.3, 0.4}, 100000);
  CHECK(chi2_goodness(fair1, prob).p() > 0.01);
  CHECK(chi2_two_sample(fair1, fair2).p() > 0.01);
  CHECK(chi2_goodness(biased, prob).p() < 1e-6);
  CHECK(chi2_two_sample(fair1, biased).p() < 1e-6);
  // An outcome of probability zero that is observed is always rejected.
  CHECK(chi2_goodness({50, 50, 1}, {0.5, 0.5, 0.0}).p() < 1e-6);
}

TEST_CASE("stats: impossible outcomes reject before pooling and at zero degrees of freedom") {
  CHECK(chi2_goodness({100000,1}, {1,0}).p() == 0);
  CHECK(chi2_goodness({99999,0,1}, {.99999,.00001,0}).p() == 0);
  Chi2 sum;
  sum += chi2_goodness({100000,1}, {1,0});
  CHECK(sum.p() == 0);
  // The expected count of 1 must be merged into the large bin: only one bin, zero dof.
  CHECK(chi2_goodness({99998,2}, {.99999,.00001}).dof == 0);
}
