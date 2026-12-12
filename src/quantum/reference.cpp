#include "quantum/reference.hpp"

#include <cmath>

namespace nosig::reference {

namespace {

using Mat4 = std::array<cplx, 16>;

// The 4x4 operator that applies K to `qubit` and the identity to the other qubit.
Mat4 embed(const Mat2& k, int qubit) {
  Mat4 m{};
  for (int s = 0; s < 2; ++s) {
    for (int s2 = 0; s2 < 2; ++s2) {
      for (int o = 0; o < 2; ++o) {
        m[static_cast<std::size_t>(4 * idx(qubit, s, o) + idx(qubit, s2, o))] =
            k[static_cast<std::size_t>(2 * s + s2)];
      }
    }
  }
  return m;
}

}  // namespace

DM2 apply_kraus(const DM2& rho, int qubit, const std::vector<Mat2>& kraus) {
  DM2 out;
  for (const Mat2& k2 : kraus) {
    const Mat4 k = embed(k2, qubit);
    for (int r = 0; r < 4; ++r) {
      for (int c = 0; c < 4; ++c) {
        cplx acc = 0.0;
        for (int a = 0; a < 4; ++a) {
          for (int b = 0; b < 4; ++b) {
            acc += k[static_cast<std::size_t>(4 * r + a)] * rho(a, b) *
                   std::conj(k[static_cast<std::size_t>(4 * c + b)]);
          }
        }
        out(r, c) += acc;
      }
    }
  }
  return out;
}

std::vector<Mat2> kraus_depolarize(double p) {
  // (1-p) rho + p I/2 tr(rho) = (1 - 3p/4) rho + (p/4) (X rho X + Y rho Y + Z rho Z)
  const double a = std::sqrt(1.0 - 0.75 * p);
  const double b = std::sqrt(0.25 * p);
  const cplx i(0.0, 1.0);
  return {Mat2{a, 0, 0, a}, Mat2{0, b, b, 0}, Mat2{0, -i * b, i * b, 0}, Mat2{b, 0, 0, -b}};
}

std::vector<Mat2> kraus_dephase(double p) {
  const double a = std::sqrt(1.0 - p);
  const double b = std::sqrt(p);
  return {Mat2{a, 0, 0, a}, Mat2{b, 0, 0, -b}};
}

std::vector<Mat2> kraus_amplitude_damp(double gamma) {
  return {Mat2{1, 0, 0, std::sqrt(1.0 - gamma)}, Mat2{0, std::sqrt(gamma), 0, 0}};
}

std::vector<Mat2> kraus_projector(Basis basis, int outcome) {
  const Ket1 v = eigenvector(basis, outcome);
  return {Mat2{v.a0 * std::conj(v.a0), v.a0 * std::conj(v.a1), v.a1 * std::conj(v.a0),
               v.a1 * std::conj(v.a1)}};
}

double bsm_project(const DM2& P, int j, const DM2& Q, int k, int outcome, DM2& out) {
  // Joint state of (P0, P1, Q0, Q1): rho4[r][c] with r = 4 * (index in P) + (index in Q).
  std::array<cplx, 256> rho4;
  for (int rp = 0; rp < 4; ++rp) {
    for (int rq = 0; rq < 4; ++rq) {
      for (int cp = 0; cp < 4; ++cp) {
        for (int cq = 0; cq < 4; ++cq) {
          rho4[static_cast<std::size_t>(16 * (4 * rp + rq) + (4 * cp + cq))] = P(rp, cp) * Q(rq, cq);
        }
      }
    }
  }
  // Bell state amplitudes beta[b1][b2] on (P_j, Q_k), outcome = 2*z + x.
  const double r = std::sqrt(0.5);
  static const double table[4][2][2] = {
      {{1, 0}, {0, 1}},    // Phi+
      {{0, 1}, {1, 0}},    // Psi+
      {{1, 0}, {0, -1}},   // Phi-
      {{0, 1}, {-1, 0}},   // Psi-
  };
  const auto& beta = table[outcome];
  // Index of the 4-qubit basis state with outer bits (a, c) and measured bits (b1, b2).
  auto index4 = [&](int a, int b1, int b2, int c) { return 4 * idx(j, b1, a) + idx(k, b2, c); };

  for (int a = 0; a < 2; ++a) {
    for (int c = 0; c < 2; ++c) {
      for (int a2 = 0; a2 < 2; ++a2) {
        for (int c2 = 0; c2 < 2; ++c2) {
          cplx acc = 0.0;
          for (int b1 = 0; b1 < 2; ++b1) {
            for (int b2 = 0; b2 < 2; ++b2) {
              for (int d1 = 0; d1 < 2; ++d1) {
                for (int d2 = 0; d2 < 2; ++d2) {
                  acc += (r * beta[b1][b2]) * (r * beta[d1][d2]) *
                         rho4[static_cast<std::size_t>(16 * index4(a, b1, b2, c) +
                                                       index4(a2, d1, d2, c2))];
                }
              }
            }
          }
          out(2 * a + c, 2 * a2 + c2) = acc;
        }
      }
    }
  }
  return out.trace();
}

}  // namespace nosig::reference
