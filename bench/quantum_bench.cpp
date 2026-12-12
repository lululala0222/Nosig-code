// ns per operation of the quantum core (Release build). Usage: quantum_bench [iterations]
#include <chrono>
#include <cstdio>
#include <cstdlib>

#include "core/rng.hpp"
#include "quantum/dm2.hpp"

using namespace nosig;

namespace {

double g_sink = 0.0;
// GCC/Clang compiler barriers: opaque inputs must be reloaded and every byte of an
// output is observable. No runtime instructions, and no scalar-only sink loophole.
template<class T> inline void opaque(T& x) { asm volatile("" : "+m"(x) : : "memory"); }
template<class T> inline void escape(const T& x) { asm volatile("" : : "m"(x) : "memory"); }

template <class F>
void bench(const char* name, long iters, F&& body) {
  const auto t0 = std::chrono::steady_clock::now();
  for (long i = 0; i < iters; ++i) body(i);
  const auto t1 = std::chrono::steady_clock::now();
  const double ns = std::chrono::duration<double, std::nano>(t1 - t0).count() / static_cast<double>(iters);
  std::printf("%-34s %8.1f ns/op\n", name, ns);
}

}  // namespace

int main(int argc, char** argv) {
  const long n = argc > 1 ? std::atol(argv[1]) : 5'000'000;
  Rng rng(1, 0);
  double f = argc > 2 ? std::atof(argv[2]) : 0.98;
  opaque(f);
  DM2 w = werner(f);
  DM2 rho = w;
  double channel_p = 1e-7, dt = 1e-6, t2 = 1.0, rate = 1e3;

  bench("werner(F)", n, [&](long i) { opaque(f); rho = werner(f + 1e-9 * static_cast<double>(i & 1)); escape(rho); });
  bench("fidelity_phi_plus (oracle)", n, [&](long) { opaque(rho); const double result = fidelity_phi_plus(rho); escape(result); });
  opaque(w); rho = w;
  bench("depolarize", n, [&](long i) { opaque(rho); opaque(channel_p); depolarize(rho, static_cast<int>(i & 1), channel_p); escape(rho); });
  bench("dephase", n, [&](long i) { opaque(rho); opaque(channel_p); dephase(rho, static_cast<int>(i & 1), channel_p); escape(rho); });
  bench("amplitude_damp", n, [&](long i) { opaque(rho); opaque(channel_p); amplitude_damp(rho, static_cast<int>(i & 1), channel_p); escape(rho); });
  g_sink += rho.trace();
  opaque(w); rho = w;
  bench("decohere (dt, T2)", n, [&](long i) { opaque(rho); opaque(dt); opaque(t2); decohere(rho, static_cast<int>(i & 1), dt, t2); escape(rho); });
  g_sink += rho.trace();
  bench("discard", n, [&](long i) { opaque(w); rho = w; discard(rho, static_cast<int>(i & 1)); escape(rho); });
  bench("pauli_correct", n, [&](long i) { opaque(rho); pauli_correct(rho, static_cast<int>(i & 1), static_cast<int>(i & 3)); escape(rho); });
  g_sink += rho.trace();
  bench("measure Z (copy + 1 draw)", n, [&](long i) { opaque(w); rho = w; g_sink += measure(rho, static_cast<int>(i & 1), Basis::Z, rng); escape(rho); });
  bench("measure X (copy + 1 draw)", n, [&](long i) { opaque(w); rho = w; g_sink += measure(rho, static_cast<int>(i & 1), Basis::X, rng); escape(rho); });
  bench("measure Y (copy + 1 draw)", n, [&](long i) { opaque(w); rho = w; g_sink += measure(rho, static_cast<int>(i & 1), Basis::Y, rng); escape(rho); });
  bench("BBM92 pair (2 measurements)", n, [&](long) {
    opaque(w); rho = w;
    const int a = measure(rho, 0, Basis::Z, rng);
    const int b = measure(rho, 1, Basis::Z, rng);
    g_sink += a + b;
    escape(rho);
  });
  DM2 p = werner(f), q = werner(f - 0.05);
  bench("bsm (1 draw, uncorrected)", n / 5, [&](long i) {
    opaque(p); opaque(q);
    const BsmResult r = bsm(p, static_cast<int>(i & 1), q, static_cast<int>((i >> 1) & 1), rng);
    escape(r);
  });
  bench("rng.uniform", n, [&](long) { const double result = rng.uniform(); escape(result); escape(rng); });
  bench("rng.exponential", n, [&](long) { opaque(rate); const double result = rng.exponential(rate); escape(result); escape(rng); });
  std::printf("(sink %g)\n", g_sink);
  return 0;
}
