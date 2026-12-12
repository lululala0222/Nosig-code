#include "store/serial_store.hpp"
#include <chrono>
#include "model/trace.hpp"
namespace nosig {
PairState* SerialPairStore::create_pair(int, lp_id_t owner, std::uint64_t uid, double f0, sim_time_t now) {
  auto* p = pool_.allocate();
  p->uid = uid; p->rho = werner(f0);
  for (auto& e : p->ep) { e.owner = owner; e.last_update = now; }
  if (trace_) trace_->op(now, owner, "create", uid);
  return p;
}
LocalResult SerialPairStore::apply(int, QubitRef q, lp_id_t caller, sim_time_t now, const LocalOp& op) {
  q = resolve(q);
  if (trace_) trace_->op(now, caller, "apply", q.pair->uid);
  const auto r = pair_ops::apply_local(*q.pair, q.qubit, caller, now, op, params_);
  if (trace_ && r.naive_taken) trace_->naive(q.pair->uid, caller, now, r.naive_fidelity);
  if (r.finalized) { if (defer_) finalized_.push_back(q.pair); else finalize(q.pair); }
  return r;
}
int SerialPairStore::bsm(int, QubitRef a, QubitRef b, lp_id_t caller, sim_time_t now, double u, std::uint64_t uid) {
  a = resolve(a); b = resolve(b);
  auto* n = pool_.allocate(); n->uid = uid;
  if (trace_) trace_->op(now, caller, "bsm", a.pair->uid, b.pair->uid, uid);
  const auto r = pair_ops::bsm_merge(*a.pair, a.qubit, *b.pair, b.qubit, *n, caller, now, u, params_);
  if (r.finalized) { if (defer_) finalized_.push_back(n); else finalize(n); }
  return r.outcome;
}
void SerialPairStore::barrier_phase(int) {
  for (auto* s : finalized_) finalize(s);
  finalized_.clear();
}
void SerialPairStore::release_tree(PairState* s) {
  for (auto* p : s->parent) if (p) release_tree(p);
  pool_.release(s); ++released_;
}
void SerialPairStore::finalize(PairState* s) {
  // Sample observation work rather than making two clock syscalls per finalized pair.
#ifndef NOSIG_NO_INSTR
  const bool sample = (++observations_ & 63) == 0;
  const auto t0 = sample ? std::chrono::steady_clock::now() : std::chrono::steady_clock::time_point{};
#endif
  const auto o = pair_ops::observe(*s);
  ++totals_.finalized;
  totals_.sifted_bits += o.sifted; totals_.sifted_errors += o.error;
  totals_.delivered_pairs += o.delivered; totals_.delivered_both += o.delivered_both;
  if (o.delivered) totals_.fidelity_sum += o.fidelity;
  if (trace_) trace_->observation(s->uid, o);
  release_tree(s);
#ifndef NOSIG_NO_INSTR
  if (sample) observe_s_ += 64 * std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
#endif
}
} // namespace nosig
