// Slow, literal reference implementations. Used only by tests (and available for debugging):
// they compute the same maps as dm2.hpp from the textbook definitions, by a different route.
#pragma once

#include <array>
#include <vector>

#include "quantum/dm2.hpp"

namespace nosig::reference {

using Mat2 = std::array<cplx, 4>;  // 2x2, row-major

// sum_i (K_i on `qubit`) rho (K_i on `qubit`)^dagger
DM2 apply_kraus(const DM2& rho, int qubit, const std::vector<Mat2>& kraus);

std::vector<Mat2> kraus_depolarize(double p);
std::vector<Mat2> kraus_dephase(double p);
std::vector<Mat2> kraus_amplitude_damp(double gamma);
std::vector<Mat2> kraus_projector(Basis basis, int outcome);

// Bell-state measurement by the book: builds the 16x16 state P (x) Q, applies the Bell
// projector on (P_j, Q_k), traces those two qubits out. Unnormalized; returns the trace.
double bsm_project(const DM2& P, int j, const DM2& Q, int k, int outcome, DM2& out);

}  // namespace nosig::reference
