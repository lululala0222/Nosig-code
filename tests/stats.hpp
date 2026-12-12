// Small statistics helpers for the tests (no external dependency).
#pragma once

#include <cmath>
#include <limits>
#include <cstdint>
#include <vector>

namespace teststats {

// Regularized upper incomplete gamma function Q(a, x) (series below a+1, continued fraction above).
inline double gamma_q(double a, double x) {
  if (x <= 0.0) return 1.0;
  const double lg = std::lgamma(a);
  if (x < a + 1.0) {
    double ap = a, sum = 1.0 / a, del = sum;
    for (int n = 0; n < 2000; ++n) {
      ap += 1.0;
      del *= x / ap;
      sum += del;
      if (std::fabs(del) < std::fabs(sum) * 1e-15) break;
    }
    return 1.0 - sum * std::exp(-x + a * std::log(x) - lg);
  }
  const double tiny = 1e-300;
  double b = x + 1.0 - a, c = 1.0 / tiny, d = 1.0 / b, h = d;
  for (int i = 1; i < 2000; ++i) {
    const double an = -i * (i - a);
    b += 2.0;
    d = an * d + b;
    if (std::fabs(d) < tiny) d = tiny;
    c = b + an / c;
    if (std::fabs(c) < tiny) c = tiny;
    d = 1.0 / d;
    const double del = d * c;
    h *= del;
    if (std::fabs(del - 1.0) < 1e-15) break;
  }
  return std::exp(-x + a * std::log(x) - lg) * h;
}

// Survival function of the chi-square distribution: P(X >= x) with `dof` degrees of freedom.
inline double chi2_sf(double x, double dof) { return gamma_q(dof / 2.0, x / 2.0); }

struct Chi2 {
  double stat = 0.0;
  int dof = 0;
  double p() const { return std::isinf(stat) ? 0.0 : (dof > 0 ? chi2_sf(stat, dof) : 1.0); }
  Chi2& operator+=(const Chi2& o) {
    stat += o.stat;
    dof += o.dof;
    return *this;
  }
};

// Two-sample homogeneity test for two histograms with the same total. Bins whose combined
// count is below `min_count` are pooled into one bin.
inline Chi2 chi2_two_sample(const std::vector<std::uint64_t>& a, const std::vector<std::uint64_t>& b,
                            double min_count = 10.0) {
  Chi2 r;
  double pool_a = 0, pool_b = 0;
  int bins = 0;
  for (std::size_t i = 0; i < a.size(); ++i) {
    const double x = static_cast<double>(a[i]), y = static_cast<double>(b[i]);
    if (x + y < min_count) {
      pool_a += x;
      pool_b += y;
      continue;
    }
    r.stat += (x - y) * (x - y) / (x + y);
    ++bins;
  }
  if (pool_a + pool_b > 0) {
    r.stat += (pool_a - pool_b) * (pool_a - pool_b) / (pool_a + pool_b);
    ++bins;
  }
  r.dof = bins > 1 ? bins - 1 : 0;
  return r;
}

// Goodness of fit of a histogram against exact probabilities. Bins with expected count below
// `min_expected` are pooled.
inline Chi2 chi2_goodness(const std::vector<std::uint64_t>& counts, const std::vector<double>& prob,
                          double min_expected = 5.0) {
  double n = 0;
  for (auto c : counts) n += static_cast<double>(c);
  Chi2 r;
  double pool_obs = 0, pool_exp = 0;
  std::vector<std::pair<double,double>> bins;
  for (std::size_t i = 0; i < counts.size(); ++i) {
    if (prob[i] == 0 && counts[i] != 0) {
      r.stat = std::numeric_limits<double>::infinity();
      return r; // impossible outcomes remain rejected even at zero dof or after pooling
    }
    const double e = n * prob[i], o = static_cast<double>(counts[i]);
    if (e < min_expected) { pool_obs += o; pool_exp += e; }
    else bins.emplace_back(o, e);
  }
  if (pool_exp > 0) {
    if (pool_exp < min_expected && !bins.empty()) {
      // Merge the sparse remainder into a well-populated bin; never test a tiny pool.
      bins[0].first += pool_obs;
      bins[0].second += pool_exp;
    } else if (pool_exp >= min_expected) bins.emplace_back(pool_obs, pool_exp);
    // A total sample smaller than the threshold has no usable chi-square bins/dof.
  }
  for (auto [o,e] : bins) r.stat += (o-e)*(o-e)/e;
  r.dof = bins.size() > 1 ? static_cast<int>(bins.size()) - 1 : 0;
  return r;
}

}  // namespace teststats
