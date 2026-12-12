#include "model/station_lp.hpp"
#include <cstdlib>
namespace nosig {
StationLP::StationLP(lp_id_t lp, std::uint64_t seed, int index, const Config& c, const ContactPlan& p)
    : Lp(lp, seed, p.lookahead_ns()), config_(c), plan_(p), index_(index),
      hub_(p.stations()[index].index_in_region % 2 == 0), cutoff_delay_(seconds_to_ns(c.station.cutoff_ms * 1e-3)), slots_(c.mode == Mode::Memory ? c.station.memories : 0), memory_(slots_.size()) {}
LocalOp StationLP::measurement() {
  LocalOp op; op.measure = true;
  op.basis = rng.below(2) ? Basis::X : Basis::Z;
  op.u_measure = rng.uniform();
  op.flip = rng.bernoulli(config_.station.e_det);
  return op;
}
bool StationLP::try_swap(std::size_t n, LpContext& ctx) {
  auto& newer = slots_[n];
  const auto old = memory_.oldest_different(newer.partner);
  if (old == MemoryIndex::none) return false;
  auto& older = slots_[old];
  ++counters.swaps_attempted;
  const bool ok = rng.bernoulli(config_.station.p_swap);
  int outcome = 0;
  if (ok) {
    const double u = rng.uniform();
    assert(pair_counter_ < (1ull << 40));
    const auto uid = (1ull << 63) | (static_cast<std::uint64_t>(id) << 40) | pair_counter_++;
    outcome = ctx.store->bsm(ctx.worker, older.handle, newer.handle, id, now_, u, uid);
    ++counters.swaps_succeeded;
  } else {
    LocalOp discard_op; discard_op.discard = true;
    ctx.store->apply(ctx.worker, older.handle, id, now_, discard_op);
    ctx.store->apply(ctx.worker, newer.handle, id, now_, discard_op);
  }
  older.busy = false; newer.busy = false;
  // The newly arriving half is not indexed yet. Its partner is excluded by the query,
  // so skipping its insert/erase gives exactly the same oldest-slot decision.
  memory_.erase(old);
  for (int side = 0; side < 2; ++side) {
    const auto& slot = side == 0 ? older : newer;
    Event result{}; result.type = EventType::SwapResult; result.b = slot.uid;
    result.flags = static_cast<std::uint8_t>(outcome | (ok ? kSwapSuccess : 0) | (side == 1 ? kSwapCorrects : 0));
    const int partner = static_cast<int>(slot.partner) - plan_.num_satellites();
    send(ctx, slot.partner, now_ + plan_.fiber_delay_ns(index_, partner), result);
  }
  return true;
}
void StationLP::handle(const Event& e, LpContext& ctx) {
  begin(e);
  if (e.type == EventType::PhotonArrival) {
    ++counters.arrivals;
    const QubitRef q{e.pair, e.qubit};
    if (config_.mode == Mode::Direct) {
      auto op = measurement(); op.acquire = true;
      ctx.store->apply(ctx.worker, q, id, now_, op);
      ++counters.measured;
      return;
    }
    const auto n = memory_.lowest_free();
    LocalOp op; op.acquire = true;
    if (n == MemoryIndex::none) {
      op.discard = true;
      ctx.store->apply(ctx.worker, q, id, now_, op);
      ++counters.discards_no_memory;
      return;
    }
    op.to_memory = true;
    ctx.store->apply(ctx.worker, q, id, now_, op);
    auto& s = slots_[n];
    s.handle = q; s.uid = e.b; s.partner = e.a; s.stored_at = now_; s.busy = true;
    ++s.generation; ++counters.stored;
    Event cutoff{}; cutoff.type = EventType::Cutoff; cutoff.a = static_cast<std::uint32_t>(n); cutoff.b = s.generation;
    send(ctx, id, now_ + cutoff_delay_, cutoff);
    if (!hub_ || !try_swap(n, ctx)) memory_.insert(n, s.uid, s.partner, now_);
  } else if (e.type == EventType::Cutoff) {
    auto& s = slots_[e.a];
    if (!s.busy || s.generation != e.b) return;
    LocalOp op; op.discard = true;
    ctx.store->apply(ctx.worker, s.handle, id, now_, op);
    s.busy = false; memory_.erase(e.a); ++counters.discards_cutoff;
  } else if (e.type == EventType::SwapResult) {
    if (hub_) std::abort();
    const auto n = memory_.find(e.b);
    if (n != MemoryIndex::none) {
      auto& s = slots_[n];
      LocalOp op;
      if ((e.flags & kSwapSuccess) == 0) { op.discard = true; ++counters.discards_swap_failed; }
      else {
        op = measurement(); op.correct = (e.flags & kSwapCorrects) != 0;
        op.bsm_outcome = e.flags & kSwapOutcomeMask; op.deliver = true;
        ++counters.delivered_halves; ++counters.measured;
      }
      const auto r = ctx.store->apply(ctx.worker, s.handle, id, now_, op);
      s.busy = false; memory_.erase(n);
      if (r.naive_taken) { counters.naive_sum += r.naive_fidelity; ++counters.naive_n; }
    }
  } else std::abort();
}
} // namespace nosig
