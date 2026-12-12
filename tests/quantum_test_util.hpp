// Helpers shared by the quantum tests.
#pragma once

#include <algorithm>
#include <cmath>
#include <vector>
#include <limits>

#include "core/rng.hpp"
#include "quantum/dm2.hpp"
#include "stats.hpp"

namespace qtest {

using nosig::cplx;
using nosig::DM2;
using nosig::Rng;

inline double max_abs_diff(const DM2& a, const DM2& b) {
  double d = 0.0;
  for (std::size_t i = 0; i < 16; ++i) {
    for (const auto x : {a.m[i], b.m[i]}) {
      if (!std::isfinite(x.real()) || !std::isfinite(x.imag()))
        return std::numeric_limits<double>::infinity();
    }
    d = std::max(d, std::abs(a.m[i] - b.m[i]));
  }
  return d;
}

// |psi0>|psi1> as a density matrix (kets need not be normalized on input).
inline DM2 product_state(std::array<cplx, 2> k0, std::array<cplx, 2> k1) {
  cplx v[4];
  double norm = 0.0;
  for (int a = 0; a < 2; ++a) {
    for (int b = 0; b < 2; ++b) {
      v[2 * a + b] = k0[static_cast<std::size_t>(a)] * k1[static_cast<std::size_t>(b)];
      norm += std::norm(v[2 * a + b]);
    }
  }
  DM2 rho;
  for (int r = 0; r < 4; ++r) {
    for (int c = 0; c < 4; ++c) rho(r, c) = v[r] * std::conj(v[c]) / norm;
  }
  return rho;
}

// Bell state m = 2*z + x (same encoding as the BSM outcome).
inline DM2 bell_state(int m) {
  const int x = m & 1;
  const double sign = (m & 2) ? -1.0 : 1.0;
  cplx v[4] = {0, 0, 0, 0};
  v[x] = std::sqrt(0.5);               // |0, x>
  v[2 + (1 - x)] = sign * std::sqrt(0.5);  // |1, 1-x>
  DM2 rho;
  for (int r = 0; r < 4; ++r) {
    for (int c = 0; c < 4; ++c) rho(r, c) = v[r] * std::conj(v[c]);
  }
  return rho;
}

// A generic full-rank, entangled two-qubit density matrix: G G^dagger / tr.
inline DM2 random_state(Rng& rng) {
  cplx g[4][4];
  for (auto& row : g) {
    for (auto& x : row) {
      // Two statements: the order of two draws inside one argument list is unspecified.
      const double re = 2.0 * rng.uniform() - 1.0;
      const double im = 2.0 * rng.uniform() - 1.0;
      x = cplx(re, im);
    }
  }
  DM2 rho;
  for (int r = 0; r < 4; ++r) {
    for (int c = 0; c < 4; ++c) {
      cplx acc = 0.0;
      for (int k = 0; k < 4; ++k) acc += g[r][k] * std::conj(g[c][k]);
      rho(r, c) = acc;
    }
  }
  rho.scale(1.0 / rho.trace());
  return rho;
}

// Hermitian, trace one, with eigenvalues >= -tol, up to floating point roundoff.
// Cholesky of rho + tol*I avoids arbitrary zero-pivot cutoffs: shifting moves every
// eigenvalue by tol, so positive definiteness of the shifted matrix is the PSD test.
// At dimension 4, long-double elimination keeps its roundoff well below double tol.
inline bool is_density_matrix(const DM2& rho, double tol = 1e-12) {
  for (auto x : rho.m)
    if (!std::isfinite(x.real()) || !std::isfinite(x.imag())) return false;
  if (std::fabs(rho.trace() - 1.0) > tol) return false;
  using Wide = std::complex<long double>;
  Wide a[4][4];
  for (int r = 0; r < 4; ++r) {
    for (int c = 0; c < 4; ++c) {
      if (std::abs(rho(r, c) - std::conj(rho(c, r))) > tol) return false;
      a[r][c] = Wide(rho(r,c).real(), rho(r,c).imag());
    }
    a[r][r] += tol;
  }
  for (int k = 0; k < 4; ++k) {
    const long double pivot = a[k][k].real();
    if (!(pivot > 0)) return false;
    for (int r = k + 1; r < 4; ++r)
      for (int c = k + 1; c < 4; ++c)
        a[r][c] -= a[r][k] * std::conj(a[c][k]) / pivot;
  }
  return true;
}

}  // namespace qtest
