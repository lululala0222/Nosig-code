#include "engine/serial_engine.hpp"
#include <algorithm>
#include <chrono>
#include "model/trace.hpp"
namespace nosig {
void SerialEngine::push(const Event& e) {
  if (pilot_ && e.type==EventType::PhotonArrival && e.qubit==0) {
    const auto ends=std::minmax(e.dst,e.a); ++pairing_[{ends.first,ends.second}];
  }
  if (legacy_) heap_.push(e); else radix_.push(e);
}
void SerialEngine::run(std::vector<std::unique_ptr<Lp>>& lps,LpContext& ctx,sim_time_t end) {
  const auto start=std::chrono::steady_clock::now();
  // Hoist the strategy branch out of the event loop.
  const auto loop=[&](auto& queue) {
    while (queue.min_time()<end) {
      const auto e=queue.pop();
      if (ctx.trace) ctx.trace->event(e);
      lps[e.dst]->handle(e,ctx); ++events_;
    }
  };
  if (legacy_) loop(heap_); else loop(radix_);
  wall_s_=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
}
std::uint64_t SerialEngine::pending_arrivals() const {
  std::uint64_t n=0;
  const auto count=[&](auto queue) { while (!queue.empty()) n+=queue.pop().type==EventType::PhotonArrival; };
  if (legacy_) count(heap_); else count(radix_);
  return n;
}
} // namespace nosig
