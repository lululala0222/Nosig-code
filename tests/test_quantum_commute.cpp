// P1: the theorem, tested directly on the quantum core.
//
// Two owners, A (qubit 0) and B (qubit 1), each apply their own sequence of operations to one
// shared two-qubit state. A parallel run may interleave the two sequences in any way that
// keeps each owner's order. The tests check, on random sequences and random states, that
//   4a. with outcomes forced, the unnormalized post-state does not depend on the interleaving;
//   4b. with outcomes sampled from per-owner random streams, the joint outcome distribution
//       does not depend on the interleaving, and equals the exact distribution;
//   5.  an oracle fidelity read is NOT covered: its value depends on the interleaving;
//   6.  outcomes are bit-identical across interleavings only when the owners act on separate
//       groups (the paper's Proposition on bit-identical results).
#include <doctest/doctest.h>

#include <cmath>
#include <cstdint>
#include <vector>

#include "core/rng.hpp"
#include "quantum/dm2.hpp"
#include "quantum_test_util.hpp"

using namespace nosig;
using namespace qtest;

namespace {

struct Op {
  enum Kind { Depolarize, Dephase, AmplitudeDamp, Decohere, Measure, Discard } kind;
  int qubit;
  double param;   // p, gamma or dt
  Basis basis;    // Measure only
};

constexpr double kT2 = 0.5;

// Applies a channel; for a measurement, forces `outcome` without normalizing.
void apply_forced(DM2& rho, const Op& op, int outcome) {
  switch (op.kind) {
    case Op::Depolarize: depolarize(rho, op.qubit, op.param); break;
    case Op::Dephase: dephase(rho, op.qubit, op.param); break;
    case Op::AmplitudeDamp: amplitude_damp(rho, op.qubit, op.param); break;
    case Op::Decohere: decohere(rho, op.qubit, op.param, kT2); break;
    case Op::Measure: measure_project(rho, op.qubit, op.basis, outcome); break;
    case Op::Discard: discard(rho, op.qubit); break;
  }
}

// Applies an operation as the simulator does; returns the outcome of a measurement, else -1.
int apply_sampled(DM2& rho, const Op& op, Rng& owner_rng) {
  if (op.kind == Op::Measure) return measure(rho, op.qubit, op.basis, owner_rng);
  apply_forced(rho, op, 0);
  return -1;
}

std::vector<Op> random_ops(Rng& rng, int qubit, int count, int max_measurements) {
  std::vector<Op> ops;
  int measurements = 0;
  for (int i = 0; i < count; ++i) {
    Op op{};
    op.qubit = qubit;
    op.kind = static_cast<Op::Kind>(rng.below(6));
    if (op.kind == Op::Measure && measurements == max_measurements) op.kind = Op::Dephase;
    if (op.kind == Op::Measure) ++measurements;
    op.param = op.kind == Op::Decohere ? rng.uniform() * 0.3 : rng.uniform();
    op.basis = static_cast<Basis>(rng.below(3));
    ops.push_back(op);
  }
  return ops;
}

// A random merge of the two owners' sequences that keeps each owner's order.
// Entry i of the result is the owner (0 or 1) who takes the i-th step.
std::vector<int> random_interleaving(Rng& rng, std::size_t n0, std::size_t n1) {
  std::vector<int> order;
  std::size_t left0 = n0, left1 = n1;
  while (left0 + left1 > 0) {
    const bool take0 = rng.below(left0 + left1) < left0;
    order.push_back(take0 ? 0 : 1);
    (take0 ? left0 : left1) -= 1;
  }
  return order;
}

int count_measurements(const std::vector<Op>& ops) {
  int n = 0;
  for (const Op& op : ops) n += op.kind == Op::Measure;
  return n;
}

struct Scenario {
  DM2 start;
  std::vector<Op> ops[2];            // ops[owner], in the owner's order
  std::vector<int> order1, order2;   // two interleavings
  int measurements[2];
  int total_measurements() const { return measurements[0] + measurements[1]; }
};

Scenario random_scenario(Rng& rng, int max_measurements_per_owner) {
  Scenario s;
  // Half of the scenarios start from a Werner pair, half from a generic entangled state.
  const bool use_werner = rng.bernoulli(0.5);
  if (use_werner) {
    const double f = 0.25 + 0.75 * rng.uniform();
    s.start = werner(f);
  } else s.start = random_state(rng);
  for (int owner = 0; owner < 2; ++owner) {
    s.ops[owner] = random_ops(rng, owner, 1 + static_cast<int>(rng.below(5)),
                              max_measurements_per_owner);
    s.measurements[owner] = count_measurements(s.ops[owner]);
  }
  s.order1 = random_interleaving(rng, s.ops[0].size(), s.ops[1].size());
  s.order2 = random_interleaving(rng, s.ops[0].size(), s.ops[1].size());
  return s;
}

// Runs the scenario in the given interleaving with forced outcomes. Bit i of `outcomes` is the
// outcome of the i-th measurement, counting owner A's measurements first, then owner B's.
DM2 run_forced(const Scenario& s, const std::vector<int>& order, std::uint32_t outcomes) {
  DM2 rho = s.start;
  std::size_t next[2] = {0, 0};
  int meas[2] = {0, s.measurements[0]};
  for (int owner : order) {
    const Op& op = s.ops[owner][next[owner]++];
    const int forced = op.kind == Op::Measure ? static_cast<int>((outcomes >> meas[owner]++) & 1u) : 0;
    apply_forced(rho, op, forced);
  }
  return rho;
}

// Runs the scenario with sampled outcomes; each owner draws from its own stream.
std::uint32_t run_sampled(const Scenario& s, const std::vector<int>& order, Rng& rng_a, Rng& rng_b) {
  DM2 rho = s.start;
  std::size_t next[2] = {0, 0};
  int meas[2] = {0, s.measurements[0]};
  std::uint32_t outcomes = 0;
  for (int owner : order) {
    const Op& op = s.ops[owner][next[owner]++];
    const int out = apply_sampled(rho, op, owner == 0 ? rng_a : rng_b);
    if (out >= 0) outcomes |= static_cast<std::uint32_t>(out) << meas[owner]++;
  }
  return outcomes;
}

}  // namespace

TEST_CASE("4a. Commutation: forced outcomes give the same unnormalized state in any interleaving") {
  Rng rng(20261114, 0);
  int compared = 0, with_two_sided_measurement = 0;
  for (int trial = 0; trial < 1000; ++trial) {
    const Scenario s = random_scenario(rng, /*max_measurements_per_owner=*/5);
    const auto outcomes = static_cast<std::uint32_t>(rng.next());  // one forced bit per measurement
    const DM2 a = run_forced(s, s.order1, outcomes);
    const DM2 b = run_forced(s, s.order2, outcomes);
    CAPTURE(trial);
    CHECK(max_abs_diff(a, b) < 1e-12);
    // The fully sequential orders (all of A then all of B, and the reverse) agree too.
    std::vector<int> a_first(s.ops[0].size(), 0), b_first(s.ops[1].size(), 1);
    a_first.insert(a_first.end(), s.ops[1].size(), 1);
    b_first.insert(b_first.end(), s.ops[0].size(), 0);
    CHECK(max_abs_diff(run_forced(s, a_first, outcomes), a) < 1e-12);
    CHECK(max_abs_diff(run_forced(s, b_first, outcomes), a) < 1e-12);
    ++compared;
    with_two_sided_measurement += (s.measurements[0] > 0 && s.measurements[1] > 0);
  }
  CHECK(compared == 1000);
  CHECK(with_two_sided_measurement > 100);  // the interesting case is well represented
}

TEST_CASE("4b. Commutation: sampled joint outcome distributions agree across interleavings") {
  // Every two-sided-measurement scenario among the first 1000 generated ones,
  // 1e5 trials per interleaving (159 scenarios, including coincident interleavings). The two outcome
  // histograms are compared with each other (two-sample chi-square) and with the exact joint
  // distribution computed from forced-outcome traces (goodness of fit). The chi-square
  // statistics are pooled over the scenarios into one test each, at p > 0.01.

  const int kTrials = 100000;
  Rng rng(42, 0);
  teststats::Chi2 between, fit1, fit2;
  int done = 0;
  std::uint64_t seed = 1000;
  for (int generated = 0; generated < 1000; ++generated) {
    const Scenario s = random_scenario(rng, /*max_measurements_per_owner=*/3);
    if (s.measurements[0] == 0 || s.measurements[1] == 0) continue;

    const std::size_t bins = std::size_t{1} << s.total_measurements();

    // Exact joint distribution: tr of the forced unnormalized state, for every outcome tuple.
    std::vector<double> exact(bins);
    double total = 0.0;
    for (std::size_t o = 0; o < bins; ++o) {
      exact[o] = run_forced(s, s.order1, static_cast<std::uint32_t>(o)).trace();
      total += exact[o];
    }
    REQUIRE(std::fabs(total - 1.0) < 1e-9);

    std::vector<std::uint64_t> h1(bins, 0), h2(bins, 0);
    ++seed;
    // Independent streams for the two interleavings: the two-sample test assumes independent
    // samples. (Test 6 looks at what happens sample by sample when the streams are shared.)
    Rng a1(seed, 0), b1(seed, 1);
    Rng a2(seed + 1'000'000, 0), b2(seed + 1'000'000, 1);
    for (int t = 0; t < kTrials; ++t) {
      ++h1[run_sampled(s, s.order1, a1, b1)];
      ++h2[run_sampled(s, s.order2, a2, b2)];
    }
    // Fixed number of draws per owner, whatever the outcomes: streams stay aligned.
    REQUIRE(a1.draws() == a2.draws());
    REQUIRE(b1.draws() == b2.draws());
    REQUIRE(a1.draws() == static_cast<std::uint64_t>(kTrials) * static_cast<std::uint64_t>(s.measurements[0]));

    between += teststats::chi2_two_sample(h1, h2);
    fit1 += teststats::chi2_goodness(h1, exact);
    fit2 += teststats::chi2_goodness(h2, exact);
    ++done;
  }
  MESSAGE("sampled scenarios: " << done);
  CHECK(done >= 100);
  MESSAGE("interleaving 1 vs 2: chi2 = " << between.stat << ", dof = " << between.dof
                                         << ", p = " << between.p());
  MESSAGE("interleaving 1 vs exact: chi2 = " << fit1.stat << ", dof = " << fit1.dof
                                             << ", p = " << fit1.p());
  MESSAGE("interleaving 2 vs exact: chi2 = " << fit2.stat << ", dof = " << fit2.dof
                                             << ", p = " << fit2.p());
  CHECK(between.p() > 0.01);
  CHECK(fit1.p() > 0.01);
  CHECK(fit2.p() > 0.01);
}

TEST_CASE("5. Negative control: an oracle fidelity read depends on the interleaving") {
  // Owner A discards its qubit (a cutoff timer fires). An observer reads the pair's fidelity
  // from the density matrix. Physically nothing distinguishes the two orders: the final state
  // is the same. The oracle value is not: this is the race of the paper's Figure 2, and the
  // reason such reads are only allowed on retired qubits, evaluated at a barrier.
  const double f0 = 0.9;

  DM2 read_first = werner(f0);
  const double seen_before = fidelity_phi_plus(read_first);
  discard(read_first, 0);

  DM2 discard_first = werner(f0);
  discard(discard_first, 0);
  const double seen_after = fidelity_phi_plus(discard_first);

  CHECK(max_abs_diff(read_first, discard_first) == 0.0);  // same physics
  CHECK(std::fabs(seen_before - f0) < 1e-15);
  CHECK(std::fabs(seen_after - 0.25) < 1e-15);            // sequential value: the pair is gone
  CHECK(std::fabs(seen_before - seen_after) > 0.5);       // the read itself differs

  // The same holds for a measurement by the other owner, on random scenarios: reading before
  // or after B's operations gives different values in most cases.
  Rng rng(7, 0);
  int differs = 0;
  const int trials = 1000;
  for (int t = 0; t < trials; ++t) {
    const Scenario s = random_scenario(rng, 2);
    DM2 rho = s.start;
    const double before = fidelity_phi_plus(rho);
    for (const Op& op : s.ops[1]) apply_forced(rho, op, 0);
    if (rho.trace() > 1e-12) differs += std::fabs(fidelity_phi_plus(rho) / rho.trace() - before) > 1e-9;
  }
  CHECK(differs > trials / 2);
}

TEST_CASE("6. Bit-identical outcomes need separate groups; shared pairs give a different sample") {
  const int trials = 20000;

  // (i) One shared pair, both owners measure in Z. Same per-owner streams, two orders.
  //     A-then-B: A's draw decides both bits. B-then-A: B's draw decides both bits.
  int differing = 0;
  Rng a1(3, 0), b1(3, 1), a2(3, 0), b2(3, 1);
  for (int t = 0; t < trials; ++t) {
    DM2 x = werner(1.0), y = werner(1.0);
    const int xa = measure(x, 0, Basis::Z, a1);
    const int xb = measure(x, 1, Basis::Z, b1);
    const int yb = measure(y, 1, Basis::Z, b2);
    const int ya = measure(y, 0, Basis::Z, a2);
    CHECK(xa == xb);  // both orders are valid samples: the bits are perfectly correlated
    CHECK(ya == yb);
    differing += (xa != ya);
  }
  // The two orders disagree whenever the two draws fall on different sides of 1/2.
  CHECK(std::fabs(differing / static_cast<double>(trials) - 0.5) < 5.0 * std::sqrt(0.25 / trials));

  // (ii) Two separate pairs (two groups): A works on one, B on the other. Any order gives
  //      exactly the same outcomes.
  Rng c1(4, 0), d1(4, 1), c2(4, 0), d2(4, 1);
  for (int t = 0; t < trials; ++t) {
    DM2 pa = werner(0.9), pb = werner(0.8);
    DM2 qa = pa, qb = pb;
    const int ra = measure(pa, 0, Basis::X, c1);
    const int rb = measure(pb, 1, Basis::Z, d1);
    const int sb = measure(qb, 1, Basis::Z, d2);
    const int sa = measure(qa, 0, Basis::X, c2);
    REQUIRE(ra == sa);
    REQUIRE(rb == sb);
  }

  // (iii) A product state is two groups as well, even though it is stored as one DM2.
  Rng e1(5, 0), f1(5, 1), e2(5, 0), f2(5, 1);
  Rng setup(6, 0);
  for (int t = 0; t < trials; ++t) {
    double u[6];
    for (double& x : u) x = setup.uniform();  // one draw per statement: the order is defined
    const DM2 start = product_state({cplx(u[0], u[1]), cplx(u[2], 0.3)},
                                    {cplx(0.2, u[3]), cplx(u[4], u[5])});
    DM2 x = start, y = start;
    const int xa = measure(x, 0, Basis::Y, e1);
    const int xb = measure(x, 1, Basis::X, f1);
    const int yb = measure(y, 1, Basis::X, f2);
    const int ya = measure(y, 0, Basis::Y, e2);
    REQUIRE(xa == ya);
    REQUIRE(xb == yb);
  }
}
