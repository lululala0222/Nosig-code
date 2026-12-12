// P1: the quantum core. Analytic checks of every operation in src/quantum/dm2.hpp.
#include <doctest/doctest.h>

#include <cmath>
#include <vector>

#include "core/rng.hpp"
#include "quantum/dm2.hpp"
#include "quantum/reference.hpp"
#include "quantum_test_util.hpp"

using namespace nosig;
using namespace qtest;

// ---------------------------------------------------------------------------------------
// Test 1. Memory decoherence of a Werner pair matches the analytic expression.
// ---------------------------------------------------------------------------------------
TEST_CASE("1. Werner decoherence: fidelity matches (F - 1/4) exp(-(dt_a + dt_b)/T2) + 1/4") {
  const double t2 = 1.0;
  for (double f0 : {1.0, 0.98, 0.869, 0.5, 0.25}) {
    for (double dt_a : {0.0, 1e-6, 0.013, 0.05, 2.0}) {
      for (double dt_b : {0.0, 0.004, 0.05, 0.7}) {
        CAPTURE(f0);
        CAPTURE(dt_a);
        CAPTURE(dt_b);
        DM2 rho = werner(f0);
        decohere(rho, 0, dt_a, t2);
        decohere(rho, 1, dt_b, t2);
        const double expected = (f0 - 0.25) * std::exp(-(dt_a + dt_b) / t2) + 0.25;
        CHECK(std::fabs(fidelity_phi_plus(rho) - expected) < 1e-12);
        // Depolarizing a Werner state gives a Werner state.
        CHECK(max_abs_diff(rho, werner(expected)) < 1e-12);
        CHECK(std::fabs(rho.trace() - 1.0) < 1e-12);
      }
    }
  }
}

TEST_CASE("1b. Decoherence composes: two intervals equal one interval of the total time") {
  // This is what makes lazy decoherence legal: the owner may apply it at its next access.
  Rng rng(11, 0);
  for (int trial = 0; trial < 100; ++trial) {
    const DM2 start = random_state(rng);
    const double t2 = 0.1 + rng.uniform();
    const double dt1 = rng.uniform() * 0.2, dt2 = rng.uniform() * 0.2;
    for (int q = 0; q < 2; ++q) {
      DM2 two_steps = start, one_step = start;
      decohere(two_steps, q, dt1, t2);
      decohere(two_steps, q, dt2, t2);
      decohere(one_step, q, dt1 + dt2, t2);
      CHECK(max_abs_diff(two_steps, one_step) < 1e-12);
    }
  }
  // An ideal memory (T2 <= 0 in the config) does not decohere.
  DM2 rho = werner(0.9);
  decohere(rho, 0, 5.0, 0.0);
  CHECK(max_abs_diff(rho, werner(0.9)) == 0.0);
}

// ---------------------------------------------------------------------------------------
// Test 2. Entanglement swapping of two Werner pairs.
// ---------------------------------------------------------------------------------------
TEST_CASE("2. Swapping Werner(F1) and Werner(F2) gives F1*F2 + (1-F1)(1-F2)/3 for every outcome") {
  for (double f1 : {1.0, 0.98, 0.9, 0.7, 0.25}) {
    for (double f2 : {1.0, 0.98, 0.85, 0.6}) {
      const double expected = f1 * f2 + (1.0 - f1) * (1.0 - f2) / 3.0;
      const DM2 P = werner(f1), Q = werner(f2);
      for (int j = 0; j < 2; ++j) {      // which qubit of P the hub holds
        for (int k = 0; k < 2; ++k) {    // which qubit of Q the hub holds
          for (int outcome = 0; outcome < 4; ++outcome) {
            CAPTURE(f1);
            CAPTURE(f2);
            CAPTURE(j);
            CAPTURE(k);
            CAPTURE(outcome);
            DM2 outer;
            const double prob = bsm_project(P, j, Q, k, outcome, outer);
            CHECK(std::fabs(prob - 0.25) < 1e-12);  // all four outcomes are equally likely
            outer.scale(1.0 / prob);
            // Without the correction the fidelity is wrong for outcomes 1..3 ...
            if (outcome != 0 && expected > 0.5) CHECK(fidelity_phi_plus(outer) < 0.5);
            // ... and either outer qubit can apply it.
            for (int corrected_qubit = 0; corrected_qubit < 2; ++corrected_qubit) {
              DM2 fixed = outer;
              pauli_correct(fixed, corrected_qubit, outcome);
              CHECK(std::fabs(fidelity_phi_plus(fixed) - expected) < 1e-12);
              CHECK(max_abs_diff(fixed, werner(expected)) < 1e-12);
            }
          }
        }
      }
    }
  }
}

TEST_CASE("2b. The BSM contraction equals the explicit 16x16 computation, for arbitrary states") {
  Rng rng(5, 0);
  for (int trial = 0; trial < 200; ++trial) {
    const DM2 P = random_state(rng), Q = random_state(rng);
    double total = 0.0;
    for (int j = 0; j < 2; ++j) {
      for (int k = 0; k < 2; ++k) {
        total = 0.0;
        for (int outcome = 0; outcome < 4; ++outcome) {
          DM2 fast, ref;
          const double w_fast = bsm_project(P, j, Q, k, outcome, fast);
          const double w_ref = reference::bsm_project(P, j, Q, k, outcome, ref);
          CHECK(std::fabs(w_fast - w_ref) < 1e-13);
          CHECK(std::fabs(bsm_weight(P, j, Q, k, outcome) - w_ref) < 1e-13);
          CHECK(max_abs_diff(fast, ref) < 1e-13);
          total += w_fast;
        }
        CHECK(std::fabs(total - 1.0) < 1e-12);  // the four Bell projectors resolve the identity
      }
    }
  }
}

TEST_CASE("2c. bsm() uses one draw, follows the outcome weights, returns a normalized state") {
  Rng setup(8, 0);
  const DM2 P = random_state(setup), Q = random_state(setup);
  double w[4];
  for (int m = 0; m < 4; ++m) w[m] = bsm_weight(P, 1, Q, 0, m);

  Rng rng(8, 1);
  const int n = 200000;
  std::vector<std::uint64_t> hist(4, 0);
  for (int i = 0; i < n; ++i) {
    const std::uint64_t before = rng.draws();
    const BsmResult r = bsm(P, 1, Q, 0, rng);
    REQUIRE(rng.draws() == before + 1);
    REQUIRE(std::fabs(r.outer.trace() - 1.0) < 1e-12);
    ++hist[static_cast<std::size_t>(r.outcome)];
  }
  const auto fit = teststats::chi2_goodness(hist, {w[0], w[1], w[2], w[3]});
  CAPTURE(fit.stat);
  CHECK(fit.p() > 0.001);
}

// ---------------------------------------------------------------------------------------
// Test 3. BBM92 on a Werner pair: the error rate between the two ends.
// ---------------------------------------------------------------------------------------
TEST_CASE("3. BBM92 on Werner(F): QBER over 1e6 samples equals 2(1-F)/3 within 3 sigma") {
  const int n = 1'000'000;
  for (double f : {0.98, 0.869}) {
    for (Basis basis : {Basis::Z, Basis::X}) {
      CAPTURE(f);
      CAPTURE(static_cast<int>(basis));
      Rng alice(2026, 0), bob(2026, 1);  // each end has its own random stream
      const DM2 pair = werner(f);
      std::uint64_t errors = 0;
      for (int i = 0; i < n; ++i) {
        DM2 rho = pair;
        const int a = measure(rho, 0, basis, alice);
        const int b = measure(rho, 1, basis, bob);
        errors += static_cast<std::uint64_t>(a != b);
      }
      const double expected = 2.0 * (1.0 - f) / 3.0;
      const double sigma = std::sqrt(expected * (1.0 - expected) / n);
      const double qber = static_cast<double>(errors) / n;
      CAPTURE(qber);
      CAPTURE(expected);
      CHECK(std::fabs(qber - expected) < 3.0 * sigma);
    }
  }
}

// ---------------------------------------------------------------------------------------
// Unit checks of the individual operations.
// ---------------------------------------------------------------------------------------
TEST_CASE("states: Werner, Bell and random test states are valid density matrices") {
  for (double f : {1.0, 0.98, 0.25}) {
    CHECK(is_density_matrix(werner(f)));
    CHECK(std::fabs(fidelity_phi_plus(werner(f)) - f) < 1e-15);
  }
  CHECK(max_abs_diff(werner(1.0), bell_state(0)) < 1e-15);
  CHECK(max_abs_diff(werner(0.25), maximally_mixed()) < 1e-15);
  for (int m = 0; m < 4; ++m) {
    CHECK(is_density_matrix(bell_state(m)));
    // pauli_correct maps Bell state m back to Phi+, from either qubit.
    for (int q = 0; q < 2; ++q) {
      DM2 rho = bell_state(m);
      pauli_correct(rho, q, m);
      CHECK(max_abs_diff(rho, bell_state(0)) < 1e-15);
    }
  }
  Rng rng(3, 0);
  for (int i = 0; i < 50; ++i) CHECK(is_density_matrix(random_state(rng)));
}

TEST_CASE("channels: closed forms equal the Kraus-operator definitions and preserve validity") {
  Rng rng(17, 0);
  for (int trial = 0; trial < 200; ++trial) {
    const DM2 start = random_state(rng);
    const double p = rng.uniform();
    for (int q = 0; q < 2; ++q) {
      DM2 a = start;
      depolarize(a, q, p);
      CHECK(max_abs_diff(a, reference::apply_kraus(start, q, reference::kraus_depolarize(p))) < 1e-13);
      CHECK(is_density_matrix(a));

      DM2 b = start;
      dephase(b, q, p);
      CHECK(max_abs_diff(b, reference::apply_kraus(start, q, reference::kraus_dephase(p))) < 1e-13);
      CHECK(is_density_matrix(b));

      DM2 c = start;
      amplitude_damp(c, q, p);
      CHECK(max_abs_diff(c, reference::apply_kraus(start, q, reference::kraus_amplitude_damp(p))) <
            1e-13);
      CHECK(is_density_matrix(c));

      DM2 d = start;
      discard(d, q);
      CHECK(max_abs_diff(d, reference::apply_kraus(start, q, reference::kraus_depolarize(1.0))) < 1e-13);
      // After a discard the pair is a product state with the lost qubit maximally mixed.
      DM2 again = d;
      discard(again, q);
      CHECK(max_abs_diff(again, d) < 1e-15);

      for (Basis basis : {Basis::Z, Basis::X, Basis::Y}) {
        double total = 0.0;
        for (int outcome = 0; outcome < 2; ++outcome) {
          DM2 m = start;
          const double w = measure_project(m, q, basis, outcome);
          CHECK(max_abs_diff(m, reference::apply_kraus(start, q,
                                                       reference::kraus_projector(basis, outcome))) <
                1e-13);
          CHECK(std::fabs(m.trace() - w) < 1e-13);
          total += w;
        }
        CHECK(std::fabs(total - 1.0) < 1e-12);
        DM2 zero = start;
        CHECK(std::fabs(measure_probability0(start, q, basis) -
                        measure_project(zero, q, basis, 0)) < 1e-13);
      }
    }
  }
}

TEST_CASE("amplitude damping moves population from |1> to |0>") {
  DM2 rho;  // |11><11|
  rho(3, 3) = 1.0;
  amplitude_damp(rho, 0, 0.3);
  CHECK(std::fabs(rho(3, 3).real() - 0.7) < 1e-15);  // still |1> on qubit 0
  CHECK(std::fabs(rho(1, 1).real() - 0.3) < 1e-15);  // decayed to |0> on qubit 0: state |01>
}

TEST_CASE("measurement: one draw, CDF inversion, collapse to the eigenstate") {
  // |+>|0>: X on qubit 0 is certain, Z on qubit 0 is a fair coin, Y is a fair coin.
  const DM2 plus0 = product_state({std::sqrt(0.5), std::sqrt(0.5)}, {1.0, 0.0});
  // |+i>|1>: Y on qubit 0 gives outcome 0 with certainty.
  const DM2 plusi1 = product_state({std::sqrt(0.5), cplx(0, std::sqrt(0.5))}, {0.0, 1.0});

  Rng rng(1, 0);
  int ones_z = 0;
  const int n = 100000;
  for (int i = 0; i < n; ++i) {
    DM2 a = plus0;
    const std::uint64_t before = rng.draws();
    CHECK(measure(a, 0, Basis::X, rng) == 0);   // certain outcome still consumes one draw
    CHECK(rng.draws() == before + 1);
    DM2 b = plusi1;
    CHECK(measure(b, 0, Basis::Y, rng) == 0);
    CHECK(measure(b, 1, Basis::Z, rng) == 1);
    DM2 c = plus0;
    const int z = measure(c, 0, Basis::Z, rng);
    ones_z += z;
    // Collapsed: repeating the same measurement gives the same outcome.
    CHECK(measure(c, 0, Basis::Z, rng) == z);
    CHECK(std::fabs(c.trace() - 1.0) < 1e-12);
  }
  CHECK(std::fabs(ones_z / static_cast<double>(n) - 0.5) < 3.0 * std::sqrt(0.25 / n));
  CHECK(rng.draws() == static_cast<std::uint64_t>(5) * n);

  // The outcome is decided by u < p0: the same stream gives the same outcomes.
  Rng r1(9, 4), r2(9, 4);
  for (int i = 0; i < 1000; ++i) {
    DM2 a = werner(0.9), b = werner(0.9);
    CHECK(measure(a, 0, Basis::X, r1) == measure(b, 0, Basis::X, r2));
  }
}

TEST_CASE("measuring one half of a Bell pair fixes the other half") {
  Rng rng(4, 0);
  for (Basis basis : {Basis::Z, Basis::X}) {
    for (int i = 0; i < 1000; ++i) {
      DM2 rho = bell_state(0);
      const int a = measure(rho, 0, basis, rng);
      CHECK(measure(rho, 1, basis, rng) == a);  // Phi+ is perfectly correlated in Z and X
    }
  }
  for (int i = 0; i < 1000; ++i) {
    DM2 rho = bell_state(0);
    const int a = measure(rho, 1, Basis::Y, rng);
    CHECK(measure(rho, 0, Basis::Y, rng) == 1 - a);  // and anti-correlated in Y
  }
}

TEST_CASE("matrix validators reject NaN, infinity, and indefinite matrices") {
  DM2 bad = werner(0.9);
  bad(0,0) = std::numeric_limits<double>::quiet_NaN();
  CHECK_FALSE(qtest::is_density_matrix(bad));
  CHECK_FALSE(qtest::max_abs_diff(bad, bad) < 1e-12);
  bad(0,0) = std::numeric_limits<double>::infinity();
  CHECK_FALSE(qtest::is_density_matrix(bad));
  CHECK_FALSE(qtest::max_abs_diff(bad, bad) < 1e-12);
  bad = DM2{};
  bad(0,0) = bad(2,2) = 0.5;
  bad(1,3) = bad(3,1) = 5e-7; // eigenvalues .5, .5, +5e-7, -5e-7
  CHECK_FALSE(qtest::is_density_matrix(bad));
}
