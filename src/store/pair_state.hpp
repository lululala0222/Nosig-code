// Shared quantum state: one PairState per entangled pair, and the operations owners apply.
//
// This file is the single implementation of pair semantics. Every store (serial, orderfree,
// central, sharded, globallock) calls the functions below; stores differ only in how they
// make a call atomic (nothing, a per-pair lock, a manager thread, one global lock).
//
// Representation. `rho` is the pair's density matrix with every channel and correction
// applied, but WITHOUT the collapse of consuming measurements. A consuming measurement is an
// owner's last operation on its qubit (it retires the qubit): its basis and outcome are
// recorded in the endpoint, and the other endpoint's later measurement is sampled from rho
// conditioned on that record. The joint outcome distribution is exactly the one obtained by
// collapsing in place (tests/test_pair_ops.cpp), and rho stays what an observer means by
// "the delivered pair": the state with all decoherence up to each consumption. That is the
// state the deferred observation reads once both endpoints are retired.
//
// Ownership (O1-O3). Each endpoint has one owner LP. Only the owner calls apply_local on it
// (NOSIG_ASSERT_OWNER in Debug builds). Ownership changes only in an `acquire` operation,
// which a receiver performs when it handles the arrival event of a photon.
#pragma once

#include <cassert>
#include <cstdint>

#include "core/spinlock.hpp"
#include "core/types.hpp"
#include "quantum/dm2.hpp"

#ifndef NDEBUG
#include <cstdio>
#include <cstdlib>
#define NOSIG_ASSERT_OWNER(cond, state, qubit, caller)                                          \
  do {                                                                                          \
    if (!(cond)) {                                                                              \
      std::fprintf(stderr,                                                                      \
                   "NOSIG_ASSERT_OWNER failed: LP %u touched qubit %d of pair %llu owned by "   \
                   "LP %u (%s:%d)\n",                                                           \
                   static_cast<unsigned>(caller), static_cast<int>(qubit),                      \
                   static_cast<unsigned long long>((state).uid),                                \
                   static_cast<unsigned>((state).ep[qubit].owner), __FILE__, __LINE__);         \
      std::abort();                                                                             \
    }                                                                                           \
  } while (0)
#else
#define NOSIG_ASSERT_OWNER(cond, state, qubit, caller) ((void)0)
#endif

namespace nosig {

// One end of a pair.
struct Endpoint {
  lp_id_t owner = kNoLp;        // the LP allowed to operate on this qubit
  sim_time_t last_update = 0;   // memory decoherence has been applied up to this time
  bool in_memory = false;       // stored in a decohering memory (false: photon, no decoherence)
  bool retired = false;         // the owner has done its last operation (measured or discarded)
  bool dead = false;            // discarded: the qubit is maximally mixed
  bool measured = false;        // consumed by a measurement; basis and outcome are recorded
  bool collapsed = false;       // the recorded measurement has been applied to rho (rare; BSM)
  bool delivered = false;       // the owner marked the pair delivered to the application
  Basis basis = Basis::Z;       // valid if measured
  std::uint8_t sampled = 0;     // valid if measured: the outcome sampled from the state
  std::uint8_t outcome = 0;     // valid if measured: the recorded bit (sampled, or flipped by
                                // a detector error); this is what sifting compares
};

struct PairState {
  DM2 rho;
  Endpoint ep[2];
  std::uint64_t uid = 0;          // unique in a run and the same in every engine
  // Per-pair lock of the order-free store. The other stores never take it.
  SpinLock lock;
  // Set by a BSM that consumed one of this pair's qubits: the other qubit now lives in
  // `forward`, as its qubit number `forward_qubit`. Handles to this state stay valid and are
  // redirected (resolve()). `forward` is written once, under this state's lock, after
  // `forward_qubit` and after the merged state is fully built; it is atomic so that a thread
  // may follow it without holding the lock.
  CopyableAtomic<PairState*> forward{nullptr};
  std::uint8_t forward_qubit = 0;
  std::uint8_t frame = 0;         // BSM outcome whose Pauli correction is still pending
  bool naive_read = false;        // naive observation mode: the delivery read has been taken
  bool finalized = false;         // both endpoints retired; queued for / past its observation
  // The two states a BSM merged into this one (null for satellite-made pairs). They are
  // released together with this state.
  PairState* parent[2] = {nullptr, nullptr};
  PairState* next_free = nullptr; // pool link
};

// What an owner holds: a pair and which of its two qubits is the owner's.
struct QubitRef {
  PairState* pair = nullptr;
  std::uint8_t qubit = 0;
};

// Follows forwarding to the state where the qubit lives now.
inline QubitRef resolve(QubitRef q) {
  for (;;) {
    PairState* const next = q.pair->forward.load();
    if (next == nullptr) return q;
    q.qubit = q.pair->forward_qubit;
    q.pair = next;
  }
}

// One atomic operation of an owner on one of its qubits. The steps that are set run in the
// order of the fields. Random numbers are drawn by the owner beforehand and passed in.
struct LocalOp {
  bool acquire = false;        // take ownership (the caller handles the photon's arrival)
  bool to_memory = false;      // with acquire: the qubit is stored; its decoherence clock starts
  bool correct = false;        // apply the Pauli correction for `bsm_outcome`
  bool deliver = false;        // mark delivered; in naive observation mode, read the fidelity
  bool measure = false;        // consuming measurement in `basis` -> retire
  bool discard = false;        // discard -> retire (dead)
  Basis basis = Basis::Z;
  std::uint8_t bsm_outcome = 0;
  double u_measure = 0.0;      // the owner's draw for the measurement outcome
  bool flip = false;           // detector error: record the opposite of the sampled outcome
};

struct LocalResult {
  int outcome = -1;            // recorded measurement outcome, or -1
  bool finalized = false;      // this operation retired the pair's last endpoint
  bool naive_taken = false;    // this operation took the pair's naive read
  double naive_fidelity = 0.0;
};

struct StoreParams {
  double t2_s = 1.0;           // memory time constant; <= 0: ideal memory
  bool naive_obs = false;      // take naive reads at delivery
};

// What the deferred observation of a finalized pair yields. Sums are kept by the caller.
struct Observation {
  bool sifted = false;         // both ends measured in the same basis
  bool error = false;          // ... and the recorded bits differ
  bool delivered = false;      // at least one end marked the pair delivered
  bool delivered_both = false;
  double fidelity = 0.0;       // oracle fidelity of rho (valid if delivered)
};

namespace pair_ops {

inline double seconds(sim_time_t ns) { return static_cast<double>(ns) * 1e-9; }

// Brings the owner's qubit up to date: applies the decoherence accrued since its last update.
inline void catch_up(PairState& s, int qubit, sim_time_t now, const StoreParams& p) {
  Endpoint& e = s.ep[qubit];
  if (e.in_memory && now > e.last_update) {
    decohere(s.rho, qubit, seconds(now - e.last_update), p.t2_s);
  }
  e.last_update = now;
}

// Probability that measuring `qubit` in `basis` gives 0, given what the other end recorded.
inline double conditional_p0(const PairState& s, int qubit, Basis basis) {
  const Endpoint& other = s.ep[1 - qubit];
  if (other.measured && !other.collapsed) {
    DM2 conditioned = s.rho;
    measure_project(conditioned, 1 - qubit, other.basis, other.sampled);
    return measure_probability0(conditioned, qubit, basis);
  }
  return measure_probability0(s.rho, qubit, basis);
}

// Applies a recorded measurement to rho for real. Needed only when a later operation is not
// local to one qubit (a BSM on a pair whose outer qubit was already measured).
inline void materialize(PairState& s, int qubit) {
  Endpoint& e = s.ep[qubit];
  if (!e.measured || e.collapsed) return;
  const double w = measure_project(s.rho, qubit, e.basis, e.sampled);
  s.rho.scale(1.0 / w);
  e.collapsed = true;
}

// NAIVE ORACLE READ (the thing retire-and-defer replaces). Called by an owner while it
// delivers: the fidelity "now", i.e. with the other qubit's memory noise up to `now` and the
// pending frame correction applied on a copy. It reads the other owner's qubit, so its value
// depends on what that owner has or has not done yet in this window.
inline double naive_fidelity(const PairState& s, int reader_qubit, sim_time_t now,
                             const StoreParams& p) {
  DM2 copy = s.rho;
  const Endpoint& other = s.ep[1 - reader_qubit];
  if (other.in_memory && !other.retired && now > other.last_update) {
    decohere(copy, 1 - reader_qubit, seconds(now - other.last_update), p.t2_s);
  }
  if (s.frame != 0) pauli_correct(copy, reader_qubit, s.frame);
  return fidelity_phi_plus(copy);
}

// One atomic operation of `caller` on its qubit `qubit` of the LIVE state `s` (already
// resolved; the caller of this function guarantees exclusive access to `s`).
inline LocalResult apply_local(PairState& s, int qubit, lp_id_t caller, sim_time_t now,
                               const LocalOp& op, const StoreParams& p) {
  Endpoint& e = s.ep[qubit];
  LocalResult r;
  (void)caller;  // used only by NOSIG_ASSERT_OWNER in Debug builds and by acquire
  assert(!e.retired);
  if (op.acquire) {
    e.owner = caller;
    e.in_memory = op.to_memory;
    e.last_update = now;
  }
  NOSIG_ASSERT_OWNER(e.owner == caller, s, qubit, caller);
  catch_up(s, qubit, now, p);
  if (op.correct) {
    pauli_correct(s.rho, qubit, op.bsm_outcome);
    s.frame ^= op.bsm_outcome;
  }
  if (op.deliver) {
    e.delivered = true;
    if (p.naive_obs && !s.naive_read) {
      s.naive_read = true;
      r.naive_taken = true;
      r.naive_fidelity = naive_fidelity(s, qubit, now, p);
    }
  }
  if (op.measure) {
    const int sampled = sample_bit(conditional_p0(s, qubit, op.basis), op.u_measure);
    e.measured = true;
    e.basis = op.basis;
    e.sampled = static_cast<std::uint8_t>(sampled);
    e.outcome = static_cast<std::uint8_t>(sampled ^ (op.flip ? 1 : 0));
    e.retired = true;
    r.outcome = e.outcome;
  } else if (op.discard) {
    discard(s.rho, qubit);
    e.dead = true;
    e.retired = true;
  }
  if (e.retired && s.ep[1 - qubit].retired) {
    s.finalized = true;
    r.finalized = true;
  }
  return r;
}

struct BsmOutput {
  int outcome = 0;         // 2*z + x
  bool finalized = false;  // the merged pair was born with both ends already retired
};

// BSM by `caller` on qubit j of P and qubit k of Q (both live, both owned by the caller,
// exclusive access to P, Q and the fresh state N). N becomes the pair of the two outer
// qubits (its qubit 0 = P's outer, qubit 1 = Q's outer) and P, Q forward to it. The outer
// endpoints keep their records, including their last-update times: their owners apply the
// decoherence accrued so far at their next access. The Pauli correction stays pending in
// N.frame until an outer owner applies it.
inline BsmOutput bsm_merge(PairState& P, int j, PairState& Q, int k, PairState& N, lp_id_t caller,
                           sim_time_t now, double u, const StoreParams& p) {
  assert(&P != &Q);
  assert(P.forward.load() == nullptr && Q.forward.load() == nullptr);
  assert(!P.ep[j].retired && !Q.ep[k].retired);
  assert(P.frame == 0 && Q.frame == 0);  // pairs with a pending correction are not swapped again
  NOSIG_ASSERT_OWNER(P.ep[j].owner == caller, P, j, caller);
  NOSIG_ASSERT_OWNER(Q.ep[k].owner == caller, Q, k, caller);
  catch_up(P, j, now, p);
  catch_up(Q, k, now, p);
  materialize(P, 1 - j);
  materialize(Q, 1 - k);

  const BsmResult res = bsm_u(P.rho, j, Q.rho, k, u);
  N.rho = res.outer;
  N.ep[0] = P.ep[1 - j];
  N.ep[1] = Q.ep[1 - k];
  N.frame = static_cast<std::uint8_t>(res.outcome);
  N.parent[0] = &P;
  N.parent[1] = &Q;
  N.finalized = N.ep[0].retired && N.ep[1].retired;

  const bool born_finalized = N.finalized;
  P.ep[j].retired = true;  // consumed by the BSM
  Q.ep[k].retired = true;
  // Publish last: from here on other owners can reach N through P or Q. N must not be
  // written again by this thread without N's lock.
  P.forward_qubit = 0;
  Q.forward_qubit = 1;
  P.forward.store(&N);
  Q.forward.store(&N);
  return {res.outcome, born_finalized};
}

// DEFERRED OBSERVATION of a finalized pair: every endpoint is retired, so no operation will
// touch the state again and reading it is safe (retire-and-defer).
inline Observation observe(const PairState& s) {
  assert(s.finalized);
  const Endpoint& a = s.ep[0];
  const Endpoint& b = s.ep[1];
  Observation o;
  if (a.measured && b.measured && a.basis == b.basis) {
    o.sifted = true;
    o.error = a.outcome != b.outcome;
  }
  o.delivered = a.delivered || b.delivered;
  o.delivered_both = a.delivered && b.delivered;
  // A correction can still be pending only if the correcting end was discarded; its qubit is
  // then maximally mixed and the correction would not change rho.
  if (o.delivered) o.fidelity = fidelity_phi_plus(s.rho);
  return o;
}

}  // namespace pair_ops

}  // namespace nosig
