// Two-qubit density matrices and the operations LPs apply to them.
//
// Conventions
//   - DM2 is a 4x4 complex matrix, row-major. Basis index of |q0 q1> is 2*q0 + q1.
//   - Every operation acts on ONE qubit of the pair (index 0 or 1) and leaves the other
//     qubit's subsystem untouched. That locality is what makes operations of different
//     owners commute (the paper's Lemma 2); tests/test_quantum_commute.cpp checks it.
//   - Channels are deterministic maps and consume no random numbers. A measurement samples
//     its outcome by inverting the CDF at exactly ONE uniform draw from the caller's RNG.
//   - Sampling functions require finite, normalized inputs (trace approximately 1).
//     Tiny unnormalized inputs may underflow contractions or overflow normalization.
//   - Sampling functions return a normalized state. The *_project functions force an outcome,
//     do not normalize, and return the outcome's probability weight; tests use them to
//     compare unnormalized post-states exactly.
//   - fidelity_phi_plus is an oracle read (no physical node can evaluate it). Protocol code
//     must not call it; only the observation module does, under retire-and-defer.
//
// Everything here is inline: these are the innermost operations of the simulator.
#pragma once

#include <array>
#include <cmath>
#include <complex>
#include <cstdint>

#include "core/rng.hpp"

namespace nosig {

using cplx = std::complex<double>;

// a * b and a * conj(b) with the textbook formula. std::complex's operator* adds a NaN
// recovery path that the compiler cannot remove without -ffast-math.
inline cplx cmul(cplx a, cplx b) {
  return {a.real() * b.real() - a.imag() * b.imag(), a.real() * b.imag() + a.imag() * b.real()};
}
inline cplx cmul_conj(cplx a, cplx b) {
  return {a.real() * b.real() + a.imag() * b.imag(), a.imag() * b.real() - a.real() * b.imag()};
}

struct alignas(64) DM2 {
  std::array<cplx, 16> m{};

  cplx& operator()(int row, int col) { return m[static_cast<std::size_t>(4 * row + col)]; }
  const cplx& operator()(int row, int col) const {
    return m[static_cast<std::size_t>(4 * row + col)];
  }
  double trace() const { return m[0].real() + m[5].real() + m[10].real() + m[15].real(); }
  void scale(double s) {
    for (auto& x : m) x *= s;
  }
};

enum class Basis : std::uint8_t { Z, X, Y };

// Basis index of the state where `qubit` has bit s and the other qubit has bit o.
constexpr int idx(int qubit, int s, int o) { return qubit == 0 ? 2 * s + o : 2 * o + s; }

// Probabilities this close to 0 or 1 are rounding noise; snapping them keeps a measurement
// from selecting an impossible outcome and then dividing by ~0.
inline constexpr double kProbSnap = 1e-15;

// ---------------------------------------------------------------------------------------
// States
// ---------------------------------------------------------------------------------------

// Werner state of fidelity F: F |Phi+><Phi+| + (1-F)/3 (I - |Phi+><Phi+|).
inline DM2 werner(double fidelity) {
  DM2 rho;
  const double off = (1.0 - fidelity) / 3.0;      // weight of each of the other Bell states
  const double same = (fidelity + off) / 2.0;     // <00|rho|00> = <11|rho|11>
  const double diff = off;                        // <01|rho|01> = <10|rho|10>
  const double coh = (fidelity - off) / 2.0;      // <00|rho|11>
  rho(0, 0) = same;
  rho(3, 3) = same;
  rho(1, 1) = diff;
  rho(2, 2) = diff;
  rho(0, 3) = coh;
  rho(3, 0) = coh;
  return rho;
}

// Maximally mixed two-qubit state I/4.
inline DM2 maximally_mixed() {
  DM2 rho;
  rho(0, 0) = rho(1, 1) = rho(2, 2) = rho(3, 3) = 0.25;
  return rho;
}

// ORACLE READ: <Phi+| rho |Phi+>. Not a physical operation (see the header comment).
inline double fidelity_phi_plus(const DM2& rho) {
  return 0.5 * (rho(0, 0).real() + rho(0, 3).real() + rho(3, 0).real() + rho(3, 3).real());
}

// ---------------------------------------------------------------------------------------
// Single-qubit channels (deterministic, no random draws)
// ---------------------------------------------------------------------------------------

// Depolarizing channel: with probability p the qubit is replaced by the maximally mixed
// state. rho -> (1-p) rho + p (I/2 (x) tr_qubit rho). On a Werner state: F -> (1-p) F + p/4.
inline void depolarize(DM2& rho, int qubit, double p) {
  cplx mixed[2][2];  // (tr_qubit rho) / 2, indexed by the other qubit
  for (int o = 0; o < 2; ++o) {
    for (int o2 = 0; o2 < 2; ++o2) {
      mixed[o][o2] = 0.5 * (rho(idx(qubit, 0, o), idx(qubit, 0, o2)) +
                            rho(idx(qubit, 1, o), idx(qubit, 1, o2)));
    }
  }
  rho.scale(1.0 - p);
  for (int s = 0; s < 2; ++s) {
    for (int o = 0; o < 2; ++o) {
      for (int o2 = 0; o2 < 2; ++o2) rho(idx(qubit, s, o), idx(qubit, s, o2)) += p * mixed[o][o2];
    }
  }
}

// Dephasing channel: rho -> (1-p) rho + p Z rho Z on the qubit.
inline void dephase(DM2& rho, int qubit, double p) {
  const double f = 1.0 - 2.0 * p;
  for (int o = 0; o < 2; ++o) {
    for (int o2 = 0; o2 < 2; ++o2) {
      rho(idx(qubit, 0, o), idx(qubit, 1, o2)) *= f;
      rho(idx(qubit, 1, o), idx(qubit, 0, o2)) *= f;
    }
  }
}

// Amplitude damping with Kraus operators K0 = diag(1, sqrt(1-gamma)), K1 = sqrt(gamma) |0><1|.
inline void amplitude_damp(DM2& rho, int qubit, double gamma) {
  const double r = std::sqrt(1.0 - gamma);
  for (int o = 0; o < 2; ++o) {
    for (int o2 = 0; o2 < 2; ++o2) {
      cplx& a = rho(idx(qubit, 0, o), idx(qubit, 0, o2));
      cplx& d = rho(idx(qubit, 1, o), idx(qubit, 1, o2));
      a += gamma * d;
      d *= 1.0 - gamma;
      rho(idx(qubit, 0, o), idx(qubit, 1, o2)) *= r;
      rho(idx(qubit, 1, o), idx(qubit, 0, o2)) *= r;
    }
  }
}

// Depolarizing probability of a memory with time constant t2_s after dt_s seconds:
// p = 1 - exp(-dt / T2). t2_s <= 0 means an ideal memory (p = 0).
// Two successive intervals compose into one: (1-p1)(1-p2) = exp(-(dt1+dt2)/T2), which is why
// decoherence can be applied lazily, when the owner next touches the qubit.
inline double decoherence_p(double dt_s, double t2_s) {
  if (t2_s <= 0.0 || dt_s <= 0.0) return 0.0;
  return -std::expm1(-dt_s / t2_s);
}

// Memory decoherence of one qubit over dt_s seconds.
inline void decohere(DM2& rho, int qubit, double dt_s, double t2_s) {
  const double p = decoherence_p(dt_s, t2_s);
  if (p > 0.0) depolarize(rho, qubit, p);
}

// Discard: the qubit is lost; it is replaced by the maximally mixed state. The owner's record
// of the endpoint (alive / retired flags) lives in the pair store, not here.
inline void discard(DM2& rho, int qubit) { depolarize(rho, qubit, 1.0); }

// Pauli X and Z on one qubit (unitary conjugation).
inline void pauli_x(DM2& rho, int qubit) {
  for (int o = 0; o < 2; ++o) {
    for (int o2 = 0; o2 < 2; ++o2) {
      std::swap(rho(idx(qubit, 0, o), idx(qubit, 0, o2)), rho(idx(qubit, 1, o), idx(qubit, 1, o2)));
      std::swap(rho(idx(qubit, 0, o), idx(qubit, 1, o2)), rho(idx(qubit, 1, o), idx(qubit, 0, o2)));
    }
  }
}
inline void pauli_z(DM2& rho, int qubit) { dephase(rho, qubit, 1.0); }

// ---------------------------------------------------------------------------------------
// Projective measurement of one qubit
// ---------------------------------------------------------------------------------------

struct Ket1 {
  cplx a0, a1;
};

// Eigenvector of the Pauli operator `basis` for outcome 0 (eigenvalue +1) or 1 (eigenvalue -1).
inline Ket1 eigenvector(Basis basis, int outcome) {
  const double r = 0.70710678118654752440;
  const double sign = outcome == 0 ? 1.0 : -1.0;
  switch (basis) {
    case Basis::Z: return outcome == 0 ? Ket1{1.0, 0.0} : Ket1{0.0, 1.0};
    case Basis::X: return Ket1{r, sign * r};
    case Basis::Y: return Ket1{r, cplx(0.0, sign * r)};
  }
  return Ket1{1.0, 0.0};
}

namespace detail {

// <v| rho |v> on `qubit`: the unnormalized 2x2 state of the other qubit.
struct Reduced {
  cplx s[2][2];
  double trace() const { return s[0][0].real() + s[1][1].real(); }
};

inline Reduced reduce(const DM2& rho, int qubit, const Ket1& v) {
  const cplx va[2] = {v.a0, v.a1};
  Reduced r;
  for (int o = 0; o < 2; ++o) {
    for (int o2 = 0; o2 < 2; ++o2) {
      cplx acc = 0.0;
      for (int a = 0; a < 2; ++a) {
        for (int b = 0; b < 2; ++b) {
          // conj(v_a) * rho[(a,o),(b,o2)] * v_b
          acc += cmul(cmul_conj(rho(idx(qubit, a, o), idx(qubit, b, o2)), va[a]), va[b]);
        }
      }
      r.s[o][o2] = acc;
    }
  }
  return r;
}

// rho = |v><v| (x) (scale * reduced)
inline void set_product(DM2& rho, int qubit, const Ket1& v, const Reduced& r, double scale) {
  const cplx va[2] = {v.a0, v.a1};
  for (int s = 0; s < 2; ++s) {
    for (int s2 = 0; s2 < 2; ++s2) {
      const cplx vv = cmul_conj(va[s], va[s2]);
      for (int o = 0; o < 2; ++o) {
        for (int o2 = 0; o2 < 2; ++o2) {
          rho(idx(qubit, s, o), idx(qubit, s2, o2)) = scale * cmul(vv, r.s[o][o2]);
        }
      }
    }
  }
}

}  // namespace detail

// Forced outcome: rho -> P rho P with P the projector of (basis, outcome). NOT normalized.
// Returns tr(P rho P), the outcome's probability if rho had trace 1.
inline double measure_project(DM2& rho, int qubit, Basis basis, int outcome) {
  const Ket1 v = eigenvector(basis, outcome);
  const detail::Reduced r = detail::reduce(rho, qubit, v);
  detail::set_product(rho, qubit, v, r, 1.0);
  return r.trace();
}

// Probability of outcome 0 (for a trace-1 state).
inline double measure_probability0(const DM2& rho, int qubit, Basis basis) {
  return detail::reduce(rho, qubit, eigenvector(basis, 0)).trace() / rho.trace();
}

// CDF inversion for a two-outcome measurement: outcome 0 iff u < p0. Probabilities within
// kProbSnap of 0 or 1 are treated as exact, so an impossible outcome is never selected.
inline int sample_bit(double p0, double u) {
  if (p0 < kProbSnap) p0 = 0.0;
  if (p0 > 1.0 - kProbSnap) p0 = 1.0;
  return u < p0 ? 0 : 1;
}

// Measures one qubit with the caller's uniform draw `u`: samples the outcome, collapses and
// renormalizes. Returns the outcome bit. The measured qubit is left in the eigenstate.
inline int measure_u(DM2& rho, int qubit, Basis basis, double u) {
  const Ket1 v0 = eigenvector(basis, 0);
  const detail::Reduced r0 = detail::reduce(rho, qubit, v0);
  if (sample_bit(r0.trace() / rho.trace(), u) == 0) {
    detail::set_product(rho, qubit, v0, r0, 1.0 / r0.trace());
    return 0;
  }
  const Ket1 v1 = eigenvector(basis, 1);
  const detail::Reduced r1 = detail::reduce(rho, qubit, v1);
  detail::set_product(rho, qubit, v1, r1, 1.0 / r1.trace());
  return 1;
}

// Same, drawing from the owner's RNG: exactly one draw, taken before looking at the state.
inline int measure(DM2& rho, int qubit, Basis basis, Rng& rng) {
  const double u = rng.uniform();
  return measure_u(rho, qubit, basis, u);
}

// ---------------------------------------------------------------------------------------
// Bell-state measurement (entanglement swapping)
// ---------------------------------------------------------------------------------------
//
// Qubit j of pair P and qubit k of pair Q sit at the same node, which measures them in the
// Bell basis. The two other ("outer") qubits end up in a joint state that the function
// returns as a DM2: its qubit 0 is P's outer qubit, its qubit 1 is Q's outer qubit.
//
// Outcome encoding (2 bits): outcome = 2*z + x, for the Bell states
//   0: Phi+ = (|00>+|11>)/sqrt2   1: Psi+ = (|01>+|10>)/sqrt2
//   2: Phi- = (|00>-|11>)/sqrt2   3: Psi- = (|01>-|10>)/sqrt2
// If both inputs were |Phi+>, the outer qubits are left in X^x Z^z |Phi+> on one of them;
// pauli_correct undoes it. The returned state is NOT corrected: the correction belongs to
// whoever owns an outer qubit, after the outcome reaches it in a message.
//
// The joint state of the four qubits is the 16x16 matrix P (x) Q. We never store it: the
// projection onto a Bell state only reads the 4 terms per output entry written below.
// bsm_project_reference (reference.hpp) builds the full 16x16 matrix; tests compare the two.

// Forced outcome. Writes the unnormalized outer state to `out`; returns its trace (the
// outcome's probability when P and Q have trace 1).
inline double bsm_project(const DM2& P, int j, const DM2& Q, int k, int outcome, DM2& out) {
  const int x = outcome & 1;
  const int z = (outcome >> 1) & 1;
  // <beta| = sum_b sgn(b) <b, b^x| / sqrt2 on (P_j, Q_k), with sgn(1) = -1 iff z.
  const double sgn[2] = {1.0, z ? -1.0 : 1.0};
  for (int a = 0; a < 2; ++a) {
    for (int c = 0; c < 2; ++c) {
      for (int a2 = 0; a2 < 2; ++a2) {
        for (int c2 = 0; c2 < 2; ++c2) {
          cplx acc = 0.0;
          for (int b = 0; b < 2; ++b) {
            for (int b2 = 0; b2 < 2; ++b2) {
              const cplx term = cmul(P(idx(j, b, a), idx(j, b2, a2)),
                                     Q(idx(k, b ^ x, c), idx(k, b2 ^ x, c2)));
              acc += (sgn[b] * sgn[b2]) * term;
            }
          }
          out(2 * a + c, 2 * a2 + c2) = 0.5 * acc;
        }
      }
    }
  }
  return out.trace();
}

// Probability weight of one outcome without building the outer state.
inline double bsm_weight(const DM2& P, int j, const DM2& Q, int k, int outcome) {
  const int x = outcome & 1;
  const int z = (outcome >> 1) & 1;
  const double sgn[2] = {1.0, z ? -1.0 : 1.0};
  double acc = 0.0;
  for (int a = 0; a < 2; ++a) {
    for (int c = 0; c < 2; ++c) {
      for (int b = 0; b < 2; ++b) {
        for (int b2 = 0; b2 < 2; ++b2) {
          const cplx term =
              cmul(P(idx(j, b, a), idx(j, b2, a)), Q(idx(k, b ^ x, c), idx(k, b2 ^ x, c)));
          acc += (sgn[b] * sgn[b2]) * term.real();
        }
      }
    }
  }
  return 0.5 * acc;
}

struct BsmResult {
  DM2 outer;    // normalized, uncorrected; qubit 0 = P's outer qubit, qubit 1 = Q's outer qubit
  int outcome;  // 2*z + x
};

// Samples the 2-bit outcome with the caller's uniform draw `u` and returns the normalized
// outer state.
inline BsmResult bsm_u(const DM2& P, int j, const DM2& Q, int k, double u) {
  double w[4];
  double total = 0.0;
  for (int m = 0; m < 4; ++m) {
    w[m] = bsm_weight(P, j, Q, k, m);
    if (w[m] < 0.0) w[m] = 0.0;
    total += w[m];
  }
  // CDF inversion; outcomes whose probability is rounding noise are never selected.
  int outcome = -1;
  int last_possible = 0;
  double cum = 0.0;
  for (int m = 0; m < 4; ++m) {
    const double p = w[m] / total;
    if (p < kProbSnap) continue;
    last_possible = m;
    cum += p;
    if (outcome < 0 && u < cum) outcome = m;
  }
  if (outcome < 0) outcome = last_possible;  // u landed in the rounding gap below 1

  BsmResult r;
  r.outcome = outcome;
  const double t = bsm_project(P, j, Q, k, outcome, r.outer);
  r.outer.scale(1.0 / t);
  return r;
}

// Same, drawing from the owner's RNG: exactly one draw.
inline BsmResult bsm(const DM2& P, int j, const DM2& Q, int k, Rng& rng) {
  const double u = rng.uniform();
  return bsm_u(P, j, Q, k, u);
}

// Pauli correction for a BSM outcome, applied to one outer qubit: X^x Z^z.
inline void pauli_correct(DM2& rho, int qubit, int outcome) {
  if (outcome & 2) pauli_z(rho, qubit);
  if (outcome & 1) pauli_x(rho, qubit);
}

}  // namespace nosig
