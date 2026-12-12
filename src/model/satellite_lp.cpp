#include "model/satellite_lp.hpp"
#include <algorithm>
#include <cmath>
#include <cstdlib>
namespace nosig {
SatelliteLP::SatelliteLP(lp_id_t lp, std::uint64_t seed, const Config& c, const ContactPlan& p, LpContext& ctx)
    : Lp(lp, seed, p.lookahead_ns()), config_(c), plan_(p) {
  hubs_.reserve(p.num_stations()); leaves_.reserve(p.num_stations());
  chains_.reserve(std::min(c.source.pairs_per_sat, p.num_stations()));
  Event e{}; e.type = EventType::ContactStep;
  send(ctx, id, 0, e);
}
void SatelliteLP::shuffle(std::vector<Visible>& v) {
  for (std::size_t n = v.size(); n > 1; --n) {
    const auto j = rng.below(n);
    std::swap(v[n-1], v[j]);
  }
}
void SatelliteLP::next_emit(std::size_t i, LpContext& ctx) {
  const double gap = rng.exponential(chains_[i].rate); // exactly one draw, also for zero rate
  if (!std::isfinite(gap) || gap >= pair_ops::seconds(step_end_ - now_)) return;
  const auto delay = std::max<sim_time_t>(1, seconds_to_ns(gap));
  if (delay >= step_end_ - now_) return;
  Event e{}; e.type = EventType::Emit; e.a = static_cast<std::uint32_t>(i); e.b = generation_;
  send(ctx, id, now_ + delay, e);
}
void SatelliteLP::handle(const Event& e, LpContext& ctx) {
  begin(e);
  if (e.type == EventType::ContactStep) {
    const int step = static_cast<int>(e.a);
    step_end_ = (static_cast<sim_time_t>(step) + 1) * plan_.step_ns();
    if (step + 1 < plan_.num_steps()) {
      Event next{}; next.type = EventType::ContactStep; next.a = e.a + 1;
      send(ctx, id, step_end_, next); // first, so its sequence number precedes emission chains
    }
    hubs_.clear(); leaves_.clear(); chains_.clear();
    for (const auto& v : plan_.visible(static_cast<int>(id), step)) {
      if (config_.mode == Mode::Direct || plan_.stations()[v.station].index_in_region % 2 == 0)
        hubs_.push_back(v);
      else leaves_.push_back(v);
    }
    shuffle(hubs_);
    if (config_.mode == Mode::Memory) shuffle(leaves_);
    const auto n = config_.mode == Mode::Direct ? hubs_.size()/2 : (hubs_.empty() ? 0 : leaves_.size());
    for (std::size_t i = 0; i < std::min<std::size_t>(config_.source.pairs_per_sat, n); ++i) {
      const auto a = config_.mode == Mode::Direct ? hubs_[2*i] : hubs_[0];
      const auto b = config_.mode == Mode::Direct ? hubs_[2*i+1] : leaves_[i];
      chains_.push_back({a.station, b.station, config_.source.rate_hz * a.eta * b.eta,
                         ContactPlan::photon_delay_ns(a.slant_m), ContactPlan::photon_delay_ns(b.slant_m)});
    }
    ++generation_;
    for (std::size_t i = 0; i < chains_.size(); ++i) next_emit(i, ctx);
  } else if (e.type == EventType::Emit) {
    if (e.b != generation_) return;
    const auto& c = chains_[e.a];
    assert(pair_counter_ < (1ull << 40));
    const auto uid = (static_cast<std::uint64_t>(id) << 40) | pair_counter_++;
    const auto base = static_cast<lp_id_t>(plan_.num_satellites());
    // c.a is the swapping hub in memory mode; direct mode uses the first endpoint.
    auto* p = ctx.store->create_pair_near(ctx.worker, id, uid, config_.source.f0, now_, base+c.a);
    Event photon{}; photon.type = EventType::PhotonArrival; photon.pair = p; photon.b = uid;
    photon.a = base + c.b; photon.qubit = 0;
    send(ctx, base + c.a, now_ + c.delay_a, photon);
    photon.a = base + c.a; photon.qubit = 1;
    send(ctx, base + c.b, now_ + c.delay_b, photon);
    ++counters.pairs_created;
    next_emit(e.a, ctx);
  } else std::abort();
}
} // namespace nosig
