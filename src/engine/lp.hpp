#pragma once
#include <cassert>
#include <cstdlib>
#include "core/rng.hpp"
#include "engine/event.hpp"
#include "model/metrics.hpp"
namespace nosig {
class Trace;
class EventSink {
 public:
  virtual ~EventSink() = default;
  virtual void push(const Event&) = 0;
};
struct LpContext {
  EventSink* sink;
  PairStore* store;
  int worker;
  Trace* trace;
};
class Lp {
 public:
  Lp(lp_id_t lp, std::uint64_t seed, sim_time_t lookahead) : id(lp), rng(seed, lp), lookahead_(lookahead) {}
  virtual ~Lp() = default;
  virtual void handle(const Event&, LpContext&) = 0;
  lp_id_t id;
  Rng rng;
  std::uint64_t next_seq = 0;
  LpCounters counters;
 protected:
  void begin(const Event& e) {
    if (static_cast<unsigned>(e.type) >= kNumEventTypes) std::abort();
    now_ = e.time;
    ++counters.events_by_type[static_cast<int>(e.type)];
  }
  void send(LpContext& ctx, lp_id_t dst, sim_time_t time, Event e) {
    assert(time >= now_);
    assert(dst == id || time - now_ >= lookahead_);
    e.src = id; e.seq = next_seq++; e.dst = dst; e.time = time;
    ctx.sink->push(e);
  }
  sim_time_t now_ = 0;
 private:
  [[maybe_unused]] sim_time_t lookahead_;
};
} // namespace nosig
